"""Runs code in a separate process: time limit, no network, a throwaway folder, and no .pyc files.

This keeps accidents (a hang, a stray network call, a file written to the
current folder) away from your project. It is not a security boundary: llmproof
runs your code the way your test suite does, so only check code you would test,
unless the workspace puts its runs in the system's sandbox (--isolate: isolate.py).
"""

from __future__ import annotations

import collections
import itertools
import json
import os
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from . import isolate, redact
from ._harness import ACTIVE_PROCESS, KILL_ON_JOB_CLOSE, PROCESS_LIMIT, PROCESS_MEMORY, memory_limit

_HERE = Path(__file__).resolve().parent


@dataclass
class Run:
    code: int | None  # exit code; None when the process was stopped for running too long
    output: str
    seconds: float

    @property
    def timed_out(self) -> bool:
        return self.code is None


BLOCKED = "network blocked by llmproof"  # what every request sent through a run's proxy gets back
OUTPUT_LIMIT = 64 * 1024  # bytes of a process's output kept: the end, where tracebacks and summaries are
_live: dict = {}  # token -> (process, Windows job) for every run going on now, so Ctrl+C can stop them all
_live_lock = threading.Lock()
_stopping = threading.Event()
_boxes: dict = {}  # LLMPROOF_BOX -> the sandbox (isolate.Box) every run of an --isolate workspace goes in


def _box(env: dict):
    """The sandbox a run goes in: its workspace's, under --isolate; None otherwise. A key of another process (the
    llmproof whose sandbox this process runs in) is no box of this one's: what runs here is in that one already. A
    run meant for a sandbox of this process's that is gone never runs outside it."""
    key = env.get("LLMPROOF_BOX") or ""
    if not key.startswith(f"{os.getpid()}-"):
        return None
    box = _boxes.get(key)
    if box is None:
        raise RuntimeError("llmproof was to run this in a sandbox that no longer exists")
    return box


class _Tail(threading.Thread):
    """Reads a process's output as it comes, keeping only the last OUTPUT_LIMIT bytes, so a process that
    floods its output can't fill memory."""

    def __init__(self, stream):
        super().__init__(daemon=True)
        self.stream, self.chunks, self.size = stream, collections.deque(), 0
        self.start()

    def run(self) -> None:
        try:
            for chunk in iter(lambda: self.stream.read1(65536), b""):
                self.chunks.append(chunk)
                self.size += len(chunk)
                while self.size - len(self.chunks[0]) >= OUTPUT_LIMIT:
                    self.size -= len(self.chunks.popleft())
        except (OSError, ValueError):
            pass

    def text(self) -> str:
        return b"".join(self.chunks)[-OUTPUT_LIMIT:].decode("utf-8", "replace")


def run(cmd: list[str], cwd: Path, env: dict, timeout: float, stalled: Callable[[], bool] | None = None) -> Run:
    """Run ``cmd`` and capture the end of its output. Stop it after ``timeout`` seconds, or once ``stalled``, asked twice a second,
    says that it gets no further; and whatever way it ends, stop everything it started that is still running: nothing a run
    starts outlives it."""
    if _stopping.is_set():
        return Run(None, "llmproof was stopped", 0.0)
    box = _box(env)
    token = secrets.token_hex(8)  # in every process the run starts, so ones that left its process group are found
    kwargs: dict = {}
    if sys.platform == "win32":  # only on windows
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:  # only on posix
        kwargs["start_new_session"] = True
    env = dict(env, LLMPROOF_RUN=token)
    scratch = None
    if env.get("LLMPROOF_TMP"):  # a workspace's run: its temporary files go as soon as it ends, not at the end
        scratch = Path(env["LLMPROOF_TMP"]) / token
        scratch.mkdir(parents=True)  # between two runs its folder is empty, and Windows' Storage Sense removes such
        env.update(TEMP=str(scratch), TMP=str(scratch), TMPDIR=str(scratch))
    memory = int(env.get("LLMPROOF_MEMORY_MB") or 0)
    if box is not None and sys.platform == "win32":  # an AppContainer, in its job object before it runs a thing
        box.allow(cmd, cwd, env)  # only on windows
        started = time.monotonic()  # only on windows
        proc = box.start(cmd, cwd, env)  # only on windows
        job = _windows_job(proc.pid, memory)  # only on windows
        proc.resume()  # only on windows
    else:
        if box is not None:  # bubblewrap
            cmd = box.command(cmd, cwd, env)
        started = time.monotonic()
        proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kwargs)
        job = _windows_job(proc.pid, memory)
    assert proc.stdout is not None  # a pipe: asked for above
    with _live_lock:
        _live[token] = (proc, job)
    tail = _Tail(proc.stdout)
    code: int | None = None
    try:
        while code is None and (left := started + timeout - time.monotonic()) > 0 and not (stalled and stalled()):
            try:
                code = proc.wait(timeout=min(left, 0.5) if stalled else left)
            except subprocess.TimeoutExpired:
                pass
    finally:
        with _live_lock:
            mine = _live.pop(token, None) is not None
        if mine:  # else stop_all has it: a job's handle is closed once, never twice
            _stop(proc, job, token)
    tail.join(timeout=5)  # a process that escaped every kill may hold the pipe open: don't wait for it
    if not tail.is_alive():
        proc.stdout.close()
    if scratch is not None:
        remove_tree(scratch)  # what can't go yet goes with the workspace
    return Run(code, tail.text()[-20000:], time.monotonic() - started)


def ask(cmd: list[str], cwd: Path, env: dict, text: str, timeout: float) -> Run:
    """Run a command that answers a prompt (an agent's CLI), with ``text`` on its standard input: never on its
    command line, where a Windows .cmd file would read it as commands. Its output is what it printed; the end of
    what it wrote to stderr follows a marker line. Stopped after ``timeout`` seconds, with all it started."""
    if _stopping.is_set():
        return Run(None, "llmproof was stopped", 0.0)
    token = secrets.token_hex(8)
    kwargs: dict = {}
    if sys.platform == "win32":  # only on windows
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:  # only on posix
        kwargs["start_new_session"] = True
    started = time.monotonic()
    proc = subprocess.Popen(cmd, cwd=str(cwd), env=dict(env, LLMPROOF_RUN=token), stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None  # pipes: asked for above
    with _live_lock:
        _live[token] = (proc, None)
    out, err = _Tail(proc.stdout), _Tail(proc.stderr)
    threading.Thread(target=_feed, args=(proc.stdin, text.encode("utf-8")), daemon=True).start()
    code: int | None = None
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        pass
    finally:
        with _live_lock:
            mine = _live.pop(token, None) is not None
        if mine:
            _stop(proc, None, token)
    for tail in (out, err):
        tail.join(timeout=5)  # a process that escaped every kill may hold a pipe open: don't wait for it
        if not tail.is_alive():
            tail.stream.close()
    return Run(code, out.text() + ASKED + err.text()[-2000:], time.monotonic() - started)


ASKED = "\n--- stderr ---\n"  # between what an agent printed and the end of what it wrote to stderr (ask)


def _feed(stream, data: bytes) -> None:
    """Write a prompt to a process's stdin and close it, so the process knows it has all of it."""
    try:
        stream.write(data)
        stream.close()
    except OSError:  # it ended, or stopped reading: what it answered says why
        pass


def stop_all() -> None:
    """Stop every run going on now, and refuse new ones: llmproof is being stopped (Ctrl+C)."""
    _stopping.set()
    with _live_lock:
        live = list(_live.items())
        _live.clear()
    for token, (proc, job) in live:
        _stop(proc, job, token)


def _windows_job(pid: int, memory_mb: int = 0):  # only on windows
    """Windows: a job object holding the run's process and everything it starts. Closing it kills every
    process still in it, and it caps how many run at once and each one's memory. None elsewhere, or when
    Windows refuses one."""
    if sys.platform != "win32":
        return None  # only on posix
    import ctypes

    from ._harness import windows_job

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    job = windows_job(KILL_ON_JOB_CLOSE | ACTIVE_PROCESS | PROCESS_MEMORY, process_memory=memory_limit(memory_mb),
                      active_processes=PROCESS_LIMIT)
    process = kernel32.OpenProcess(0x0101, False, pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
    try:
        if job and process and kernel32.AssignProcessToJobObject(job, process):
            return job
    finally:
        if process:
            kernel32.CloseHandle(process)
    if job:
        kernel32.CloseHandle(job)
    return None


def _stop(proc: subprocess.Popen, job, token: str) -> None:
    """End a run: its process if it still runs, and anything it started that is still running."""
    if sys.platform == "win32" and job is not None:  # only on windows, where a job object is made
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.TerminateJobObject(job, 1)
        kernel32.CloseHandle(job)
    elif sys.platform == "win32":  # only on windows
        if proc.poll() is None:  # never for a process that has ended: its number may be someone else's by now
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:  # only on posix
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # the run's process group, even after its first process ended
        except (ProcessLookupError, PermissionError):
            pass
        for pid in _marked(token):  # and what left the group: a child in its own session, a daemon
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def _marked(token: str) -> list[int]:  # only on posix
    """This user's processes that carry a run's token in their environment (Linux and macOS). No bug is planted in
    the two lines that match it (mutmut, and llmproof's own): `not in` there kills every other process of this user,
    on GitHub's runners the runner's own (mutmut run 50030325505 lost its runner)."""
    mark = f"LLMPROOF_RUN={token}".encode()
    found: list[int] = []
    if sys.platform.startswith("linux"):  # only on linux
        try:
            entries = [e.name for e in os.scandir("/proc") if e.name.isdigit()]
        except OSError:
            return found
        for name in entries:
            try:
                with open(f"/proc/{name}/environ", "rb") as fh:
                    if mark in fh.read().split(b"\0"):  # pragma: no mutate
                        found.append(int(name))
            except OSError:
                continue
    elif sys.platform == "darwin":  # only on macos
        try:
            # -E adds each process's environment; on macOS -e means "every process", not that
            out = subprocess.run(["ps", "-axwwE", "-o", "pid=,command="], capture_output=True, timeout=30).stdout
        except (OSError, subprocess.SubprocessError):
            return found
        for line in out.splitlines():
            words = line.split()
            if mark in words[1:] and words[0].isdigit():  # pragma: no mutate
                found.append(int(words[0]))
    return [pid for pid in found if pid != os.getpid()]


def find_python(root: Path, explicit: str | None = None) -> str:
    """The interpreter that runs the project's tests: --python, the active virtualenv, ./.venv, or this one."""
    if explicit:
        return explicit
    candidates = [os.environ.get("VIRTUAL_ENV")] + [str(root / name) for name in (".venv", "venv", "env")]
    for venv in candidates:
        if not venv:
            continue
        exe = Path(venv) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if exe.is_file():
            return str(exe)
    return sys.executable


# Environment variables that look like credentials. The code under test never sees them:
# a planted bug or a stray test must not be able to read a token and send it anywhere.
_SECRET_NAME = re.compile(
    r"TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY|CREDENTIAL|_KEY$|_DSN$"
    r"|DATABASE_URL$|^AWS_|^AZURE_|^GCP_|^GOOGLE_APPLICATION_CREDENTIALS$|^GITHUB_|^GH_|^NPM_|^PYPI_|^TWINE_"
    r"|^SSH_AUTH_SOCK$", re.IGNORECASE)
_HARMLESS = {"GITHUB_ACTIONS"}  # just says "this is CI"; some tools change their output for it


def scrub(environ: dict, keep=()) -> tuple[dict, list[str]]:
    """A copy of ``environ`` without secret-looking variables, and the names that were removed. A
    variable counts by its name (API_TOKEN) or by its value (a URL holding a password, a token in a
    known format), whatever it is called."""
    kept = {name.upper() for name in keep} | _HARMLESS
    env, hidden = {}, []
    for name, value in environ.items():
        if name.upper() not in kept and (_SECRET_NAME.search(name) or redact.looks_secret(value)):
            hidden.append(name)
        else:
            env[name] = value
    return env, sorted(hidden)


def own_folder(root: Path, out: str) -> Path:
    """llmproof's folder in a project (.llmproof), made on first use with a .gitignore that keeps all
    of it out of commits. A folder that is, or holds, a symbolic link or a Windows junction is refused:
    a cloned repository could point it, or a file in it, anywhere, and llmproof would write there."""
    folder = root / out
    found = [folder] if is_link(folder) else _links_in(folder)
    if found:
        raise OSError(f"{found[0]} is a symbolic link or a junction; llmproof writes only to real files and "
                      "folders inside your project")
    folder.mkdir(parents=True, exist_ok=True)
    ignore = folder / ".gitignore"
    if not ignore.exists():
        try:
            write_own(ignore, "# Written by llmproof: nothing in this folder belongs in a commit.\n*\n")
        except OSError:
            # Another check, started at the same moment, wrote it first: Windows can refuse this replace
            # (Access is denied) while that file is still open. Its file is as good as this one.
            if not ignore.exists():
                raise
    return folder


def is_link(path) -> bool:
    """A symbolic link, or on Windows a reparse point other than a cloud file's placeholder, such as a junction
    (which is_symlink() misses)."""
    info = _listing(path)
    return info is not None and _is_link(info)


def _listing(path):
    """``path``'s own details, never following it, with its reparse tag on Windows. os.lstat opens a link itself,
    but follows a reparse point that is none (a cloud file's placeholder) and then reports the attribute without
    its tag; the listing of the folder that holds it has the tag. None when there is nothing there."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if getattr(info, "st_file_attributes", 0) & _REPARSE_POINT and not info.st_reparse_tag:
        folder, name = os.path.split(os.path.abspath(path))
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if os.path.normcase(entry.name) == os.path.normcase(name):
                        return entry.stat(follow_symlinks=False)
        except OSError:
            pass
    return info  # with no tag, a link, as every reparse point with a tag unknown here is


def unavailable(path) -> str | None:
    """Why a file kept online only (a cloud file's placeholder: OneDrive's Files On-Demand) can't be read here,
    such as no connection; None when it isn't one, or when it downloads."""
    info = _listing(path)
    if info is None or not (_cloud(info) or getattr(info, "st_file_attributes", 0) & _ONLINE_ONLY):
        return None
    try:
        with open(path, "rb") as fh:
            fh.read(1)  # the cloud service downloads it now, or says why it can't
    except OSError as exc:
        return exc.strerror or str(exc)
    return None


def _links_in(folder: Path) -> list[Path]:
    """The links and junctions anywhere inside ``folder``, never looking through one."""
    found, todo = [], [str(folder)]
    while todo:
        try:
            entries = list(os.scandir(todo.pop()))
        except OSError:
            continue
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if _is_link(info):
                found.append(Path(entry.path))
            elif stat.S_ISDIR(info.st_mode):
                todo.append(entry.path)
    return sorted(found)


def write_own(path: Path, data) -> None:
    """Write one of llmproof's own files whole. A link found at its name is replaced, never followed, and
    nothing reading the file ever sees half of it."""
    if is_link(path.parent):
        raise OSError(f"{path.parent} is a symbolic link or a junction; llmproof writes only to real folders")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data.encode("utf-8") if isinstance(data, str) else data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


PREFIX = "llmproof-"  # every workspace's name starts with it, and the sweep touches nothing else
_NAME = re.compile(r"llmproof-[a-z0-9_]{8}")  # what mkdtemp makes of the prefix
_LOCK = ".in-use"  # held, locked, by the process a workspace belongs to; the lock dies with it
_KEPT = ".kept"  # a workspace you asked to keep (--keep): the sweep leaves it to you


def _lock(handle) -> bool:
    try:
        if sys.platform == "win32":  # only on windows
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:  # only on posix
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _hold(path: Path):
    """The open, locked file that says a workspace is in use, or None if it can't be locked here."""
    handle = open(path, "a+b")  # noqa: SIM115 (held for the workspace's life; children don't inherit it)
    if not _lock(handle):
        handle.close()
        return None
    return handle


def take_lock(path: Path):
    """The open, locked file at ``path``, or None while another process, or thread, holds it. Closing it, or
    the process ending, lets go."""
    return _hold(path)


def _in_use(folder: Path) -> bool:
    """Whether a live process holds the folder's lock. Judging a folder never writes to it."""
    try:
        handle = open(folder / _LOCK, "r+b")  # noqa: SIM115
    except FileNotFoundError:
        return False  # made by an llmproof older than the lock
    except OSError:
        return True  # it can't even be opened: not ours to judge
    try:
        if not _lock(handle):
            return True
        if sys.platform == "win32":  # only on windows
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return False
    finally:
        handle.close()


def _workspace(folder: Path) -> bool:
    """Whether llmproof made ``folder`` for a check, and you didn't ask to keep it: mkdtemp named it, and it
    holds the lock file (or, from before the lock, llmproof's harness). A folder of yours that only shares
    the prefix, such as a clone named llmproof-llmshift, is never one."""
    if not _NAME.fullmatch(folder.name) or os.path.lexists(folder / _KEPT):
        return False
    return (folder / _LOCK).is_file() or (folder / "bin" / "llmproof_harness.py").is_file()


_EXTENDED = "\\\\?\\"  # Windows' extended-length prefix: paths under it may pass 260 characters


def _long(path: str) -> str:
    """A path Windows can reach past 260 characters (its extended-length form), and so can every path joined
    under it; unchanged elsewhere."""
    if os.name == "nt" and not path.startswith(_EXTENDED):
        return _EXTENDED + os.path.abspath(path)  # only on windows
    return path


def _shown(path: str) -> str:
    return path[len(_EXTENDED):] if path.startswith(_EXTENDED) else path


def _made_here(folder: str | Path) -> bool:
    """Whether ``folder``, given in full, is a folder llmproof made for a check or lies inside one: a folder named
    as mkdtemp names a workspace is on the way to it. llmproof removes nothing else, so no wrong path (a bug, an
    empty setting) can take your files with it."""
    given = str(folder)
    return os.path.isabs(given) and any(_NAME.fullmatch(part) for part in Path(os.path.normpath(_shown(given))).parts)


def _refusal(folder: str | Path) -> str:
    return f"{_shown(str(folder))}: not a folder llmproof made; llmproof removes nothing else"


def _list(path: str) -> list[os.DirEntry[str]]:
    """The entries of the folder at ``path``, given in full. Given None, os.scandir lists the current folder: one
    bug planted in _remove_workspace (``top = None``) did, and the cleanup removed all the current folder held, a
    checkout's .git and source among it (mutmut runs 50044407077 and 50800189864)."""
    if not os.path.isabs(path):
        raise ValueError(f"llmproof lists only a folder given in full, never the current one: {path!r}")
    return list(os.scandir(path))


_REPARSE_POINT = 0x400  # stat.FILE_ATTRIBUTE_REPARSE_POINT: Python has it everywhere, its type stubs on Windows only
_CLOUD, _CLOUD_FAMILY = 0x9000001A, 0xFFFF0FFF  # IO_REPARSE_TAG_CLOUD, and CLOUD_1 to CLOUD_F with it
_ONLINE_ONLY = 0x400000 | 0x40000  # FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS, RECALL_ON_OPEN: the contents aren't here


def _cloud(info) -> bool:
    """A cloud file's placeholder (OneDrive's Files On-Demand, or another sync service built on Windows's cloud
    files): a reparse point, but no link. The file or folder is where it is; only its contents may be online."""
    return bool(getattr(info, "st_file_attributes", 0) & _REPARSE_POINT) and \
        getattr(info, "st_reparse_tag", 0) & _CLOUD_FAMILY == _CLOUD


def _is_link(info) -> bool:
    """A symbolic link, or on Windows any reparse point but a cloud file's placeholder: junctions, WSL's links,
    app execution aliases and every tag not known here are links, never followed."""
    reparse = getattr(info, "st_file_attributes", 0) & _REPARSE_POINT
    return stat.S_ISLNK(info.st_mode) or bool(reparse) and not _cloud(info)


def _writable(path: str) -> None:
    """Let the owner read and write the entry at ``path``, and open it if it is a folder. What a link points to is
    never changed: on Linux and macOS os.chmod follows a link, and gave the file that a link in a read-only folder
    pointed to the link's own mode, 777, which lets any user write to it. There a link's own mode never stops its
    removal, only its folder's; on Windows its own read-only flag does, and chmod clears that flag, following
    nothing (its follow_symlinks is False by default there, and before Python 3.13 it could only be)."""
    info = os.stat(path, follow_symlinks=False)
    mode = info.st_mode | stat.S_IWRITE | stat.S_IREAD | (stat.S_IEXEC if stat.S_ISDIR(info.st_mode) else 0)
    if not _is_link(info) or os.name == "nt":
        os.chmod(path, mode)


def _retry(remove, path: str, problems: list[str]) -> None:
    """Remove one entry, clearing a read-only flag and waiting briefly for another program to let go. The try
    after clearing the flag comes at once: git makes its objects read-only, and waiting before each of them
    cost 38 s on one run of llmshift's tests."""
    for wait in (0.0, 0.0, 0.1, 0.5):
        if wait:
            time.sleep(wait)
        try:
            remove(path)
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            error = exc
            for target in (path, os.path.dirname(path)):  # a read-only file, or a folder that can't be written
                try:
                    _writable(target)
                except OSError:
                    pass
    problems.append(f"{_shown(path)}: {error.strerror or error}")


def _remove(path: str, problems: list[str], info: os.stat_result | None = None) -> None:
    if info is None:
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return
        except OSError as exc:
            problems.append(f"{_shown(path)}: {exc.strerror or exc}")
            return
    if _is_link(info):  # the link itself goes; what it points to is never touched
        is_dir = stat.S_ISDIR(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x10)
        _retry(os.rmdir if is_dir and os.name == "nt" else os.unlink, path, problems)
        return
    if not stat.S_ISDIR(info.st_mode):
        _retry(os.unlink, path, problems)
        return
    try:
        entries = _list(path)
    except OSError:
        try:  # a folder that can't be read: make it readable, then try once more
            os.chmod(path, stat.S_IRWXU)
            entries = _list(path)
        except OSError as exc:
            problems.append(f"{_shown(path)}: {exc.strerror or exc}")
            return
    for entry in entries:
        try:  # on Windows the listing already holds what lstat would say: no call per entry
            found = entry.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue
        except OSError:
            found = None
        _remove(entry.path, problems, found)
    _retry(os.rmdir, path, problems)


def remove_tree(folder: Path) -> list[str]:
    """Remove a folder llmproof made, and everything in it, never following a link or junction out of
    it, and clearing read-only flags as it goes. Returns what could not be removed, as "path: why". A folder that
    is not one llmproof made, nor inside one, is refused, and nothing in it is touched."""
    if not _made_here(folder):
        return [_refusal(folder)]
    problems: list[str] = []
    _remove(_long(str(folder)), problems)
    return problems


def _remove_workspace(folder: Path) -> list[str]:
    """Remove a workspace, the files that mark it as one (its lock file, its harness) last: a workspace that
    could not all be removed (a file another program holds) still says what it is, so a later sweep finishes it."""
    if not _made_here(folder):
        return [_refusal(folder)]
    top = _long(str(folder))
    problems: list[str] = []
    try:
        entries = _list(top)
    except FileNotFoundError:
        return problems
    except OSError as exc:
        return [f"{_shown(top)}: {exc.strerror or exc}"]
    for entry in entries:
        if entry.name in (_LOCK, "bin"):
            continue
        try:
            info = entry.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue
        except OSError:
            info = None
        _remove(entry.path, problems, info)
    return problems or remove_tree(folder)


def _sweepable(folder: Path) -> bool:
    """Whose folders a sweep may judge. POSIX checks each folder's owner. On Windows, owners are costly to
    read, so only a temporary folder inside the user's own profile (the default) is swept."""
    if os.name != "nt":  # only on posix
        return True
    profile = os.path.abspath(os.environ.get("USERPROFILE") or os.path.expanduser("~"))  # only on windows
    return os.path.normcase(str(folder.resolve())).startswith(os.path.normcase(profile) + os.sep)  # only on windows


def sweep(folder: Path | None = None, older_than: float = 24 * 3600, limit: int | None = None) -> list[Path]:
    """Remove workspaces that runs left behind (a killed run never cleans up): only folders llmproof made
    for a check, untouched for ``older_than`` seconds, this user's, that no live run holds, never through a
    link. Returns the folders it removed, at most ``limit`` of them."""
    folder = Path(folder or tempfile.gettempdir())
    if not _sweepable(folder):
        return []
    removed: list[Path] = []
    now = time.time()
    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name)
    except OSError:
        return removed
    for entry in entries:
        if limit is not None and len(removed) >= limit:
            break
        if not entry.name.startswith(PREFIX):
            continue
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        if sys.platform == "win32":  # only on windows
            mine = True  # Windows: _sweepable already kept the sweep to this user's own temporary folder
        else:  # only on posix
            mine = info.st_uid == os.getuid()
        if _is_link(info) or not stat.S_ISDIR(info.st_mode) or now - info.st_mtime < older_than or not mine:
            continue
        path = Path(entry.path)
        if _workspace(path) and not _in_use(path) and not _remove_workspace(path):
            removed.append(path)
    return removed


_REFUSAL = (f"HTTP/1.1 403 {BLOCKED}\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: {len(BLOCKED) + 1}"
            f"\r\nConnection: close\r\n\r\n{BLOCKED}\n").encode()


class Refuser:
    """The proxy every process a check starts is pointed at (HTTP_PROXY and the rest): a listener of llmproof's
    own on a free port of this machine. It answers every request, and every CONNECT, with a 403 "network blocked
    by llmproof" and closes, so curl, pip, git, and Go's and Node's HTTP clients fail here in milliseconds instead
    of leaving the machine. A port where nothing listens would take Windows two seconds to refuse each time, and
    another program could be listening there: the discard server of Windows' Simple TCP/IP Services takes a
    request and never answers it. Only the request's first lines are read, never kept, and never parsed."""

    AT_ONCE = 32  # connections answered at the same time, each in a thread of its own; more are closed as they come
    WAIT = 2.0  # seconds a connection gets to send its request's first lines before it is answered anyway

    def __init__(self) -> None:
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.bind(("127.0.0.1", 0))  # this machine only, a port the system picks
        self._server.listen(64)
        self.address = self._server.getsockname()
        self.url = f"http://127.0.0.1:{self.address[1]}"
        self._closing = threading.Event()
        self._slots = threading.BoundedSemaphore(self.AT_ONCE)
        self._thread = threading.Thread(target=self._serve, name="llmproof-refuser", daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        try:
            while True:
                try:
                    conn, _ = self._server.accept()
                except OSError:
                    return
                if self._closing.is_set():
                    conn.close()
                    return
                if not self._slots.acquire(blocking=False):
                    conn.close()  # a flood: closed at once, which fails as fast
                    continue
                try:
                    threading.Thread(target=self._answer, args=(conn,), name="llmproof-refusal", daemon=True).start()
                except RuntimeError:  # no thread to spare: closed at once too
                    self._slots.release()
                    conn.close()
        finally:
            self._server.close()

    def _answer(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(self.WAIT)
            head = b""
            try:
                while b"\r\n\r\n" not in head and len(head) < 65536:
                    part = conn.recv(65536)
                    if not part:
                        break
                    head += part
            except OSError:
                pass  # nothing more came in time: answered anyway
            conn.sendall(_REFUSAL)
            conn.shutdown(socket.SHUT_WR)
            conn.settimeout(1.0)
            for _ in range(16):  # what else was sent (a body) is read, so closing can't reset the connection
                if not conn.recv(65536):  # before the answer is read
                    break
        except OSError:
            pass
        finally:
            conn.close()
            self._slots.release()

    def close(self) -> None:
        if self._closing.is_set():
            return
        self._closing.set()
        try:
            socket.create_connection(self.address, timeout=1).close()  # wakes the listener, which then stops
        except OSError:
            pass
        self._thread.join(timeout=2)


class Workspace:
    """A temporary folder for one check: the harness, the old code, job files, scratch folders, and the proxy
    that refuses every request its processes send (Refuser)."""

    def __init__(self, keep: bool = False, keep_env=(), parent: Path | None = None, memory_mb: int = 0,
                 isolate_runs: bool = False, project: Path | None = None):
        made = tempfile.mkdtemp(prefix=PREFIX, dir=parent)
        # By the name the system has for it, which is how Python, pytest and Node name the files in it: macOS's temporary folder is
        # reached through a link (/var leads to /private/var). Windows names a folder as it was asked for (and mkdtemp doesn't
        # give it in full before Python 3.12).
        self.dir = Path(os.path.abspath(made) if os.name == "nt" else os.path.realpath(made))
        # --isolate: every run of this workspace goes in the system's sandbox, which may read ``project``. Made
        # first, so that on Windows all the workspace holds (the harness, the old code) can be read in it.
        self.box: isolate.Box | None = None
        self._box_key = ""
        if isolate_runs:
            try:
                self.box = isolate.Box(self.dir, project)
            except BaseException:
                remove_tree(self.dir)
                raise
            self._box_key = f"{os.getpid()}-{secrets.token_hex(8)}"
            _boxes[self._box_key] = self.box
        self._lock = _hold(self.dir / _LOCK)
        # Everything the processes a check starts write to their own temporary folder (pytest's, a nested
        # run's, go build's) lands inside the workspace, and goes when it goes.
        self.tmp = self.dir / "tmp"
        self.tmp.mkdir()
        self.keep = keep
        self.memory_mb = memory_mb  # each process's cap; 0: half this machine's memory, at least 2 GB
        if keep:
            (self.dir / _KEPT).write_text("Kept by --keep: llmproof never removes this folder.\n", encoding="utf-8")
        self._environ, self.hidden = scrub(dict(os.environ), keep_env)
        self.bin = self.dir / "bin"
        self.base = self.dir / "base"
        self.bin.mkdir()
        shutil.copyfile(_HERE / "_harness.py", self.bin / "llmproof_harness.py")
        shutil.copyfile(_HERE / "_files.py", self.bin / "llmproof_files.py")
        shutil.copyfile(_HERE / "_programs.py", self.bin / "llmproof_programs.py")
        shutil.copyfile(_HERE / "_shapes.py", self.bin / "llmproof_shapes.py")
        shutil.copyfile(_HERE / "_plugin.py", self.bin / "llmproof_plugin.py")
        shutil.copyfile(_HERE / "_pytest_main.py", self.bin / "llmproof_pytest.py")
        shutil.copyfile(_HERE / "_jsharness.mjs", self.bin / "llmproof_harness.mjs")
        shutil.copyfile(_HERE / "_jsresolve.mjs", self.bin / "llmproof-resolve.mjs")
        shutil.copyfile(_HERE / "_jsguard.mjs", self.bin / "llmproof-guard.mjs")
        self.links: list[Path] = []  # links into your project, removed before the folder is
        self.left_out: set[str] = set()  # what the old commit has and its copy (base) doesn't (gitdiff.export_tree)
        (self.dir / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        self._ids = itertools.count(1)
        self.proxy = Refuser()

    @property
    def harness(self) -> Path:
        return self.bin / "llmproof_harness.py"

    @property
    def js_harness(self) -> Path:
        return self.bin / "llmproof_harness.mjs"

    @property
    def js_resolve(self) -> Path:
        return self.bin / "llmproof-resolve.mjs"

    def link_packages(self, root: Path, tree: Path) -> None:
        """Point ``tree``'s node_modules folders at the project's, so the old version of the code
        imports the same packages. Links, not copies: nothing is written into your project."""
        for found in sorted(root.glob("node_modules")) + sorted(root.glob("*/node_modules")) + \
                sorted(root.glob("*/*/node_modules")):
            rel = found.relative_to(root)
            link = tree / rel
            if "node_modules" in rel.parts[:-1] or link.exists() or not found.is_dir():
                continue
            link.parent.mkdir(parents=True, exist_ok=True)
            try:
                if sys.platform == "win32":  # only on windows
                    import _winapi  # a directory junction: needs no special permission on Windows
                    _winapi.CreateJunction(str(found), str(link))
                else:  # only on posix
                    os.symlink(found, link, target_is_directory=True)
            except (OSError, ImportError, AttributeError):
                continue
            self.links.append(link)

    def scratch(self) -> Path:
        """A new, empty folder for one process to run in. Code that writes files where it runs
        (a session file, a cache) must not change what the next run, or the other version, sees."""
        path = self.dir / f"run-{next(self._ids)}"
        path.mkdir()
        return path

    def file(self, stem: str, data=None) -> Path:
        """A fresh file path in the workspace, optionally holding ``data`` as JSON."""
        path = self.dir / f"{stem}-{next(self._ids)}.json"
        if data is not None:
            path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def home(self, root: Path, inner: Iterable[str], shared: list[str]) -> dict:
        """Where the code that runs finds your files (_files.install): in your project's folder, and in those inside it that its
        imports start from (inner). shared: the files git keeps whose names say they hold secrets (gitdiff.kept_secrets)."""
        folders = [os.path.normpath(os.path.join(root, folder)) for folder in dict.fromkeys((".", *inner))]
        return {"root": str(root), "folders": folders, "workspace": str(self.dir), "shared": shared, "hidden": self.hidden}

    def env(self, extra: dict | None = None) -> dict:
        # llmproof's own controls are set for each process it starts, never inherited: run inside a test
        # suite llmproof is checking (its own), an outer run's LLMPROOF_SELECT would deselect every test.
        env = {k: v for k, v in self._environ.items() if not k.upper().startswith("LLMPROOF_")}
        env["PYTHONPATH"] = os.pathsep.join(p for p in (str(self.bin), env.get("PYTHONPATH")) if p)
        env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0", "PYTHONIOENCODING": "utf-8",
                    "PYTHONUTF8": "1", "LLMPROOF_NO_NETWORK": "1", "LLMPROOF_MEMORY_MB": str(self.memory_mb),
                    "TEMP": str(self.tmp), "TMP": str(self.tmp), "TMPDIR": str(self.tmp), "LLMPROOF_TMP": str(self.tmp)})
        env.pop("PYTEST_ADDOPTS", None)  # the user's extra options could reorder or parallelise runs
        # Python and Node refuse other machines in the process itself; what a run starts besides (curl, pip,
        # git, Go's HTTP client, Node's fetch) is sent to llmproof's own proxy, which refuses it at once, so a
        # stray request fails here instead of leaving the machine. Your own machine is left out of it.
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            env[name] = self.proxy.url
        env.update(NO_PROXY="localhost,127.0.0.1,::1", no_proxy="localhost,127.0.0.1,::1", NODE_USE_ENV_PROXY="1")
        if self.box is not None:  # --isolate: a home folder of its own, and the box the run goes in
            self.box.adjust(env)
            env["LLMPROOF_BOX"] = self._box_key
        env.update(extra or {})
        return env

    def cleanup(self) -> list[str]:
        """Remove the workspace. Returns what could not be removed ("path: why"), which the check reports."""
        self.proxy.close()
        _boxes.pop(self._box_key, None)
        for link in self.links:  # first, so removing the folder can never reach into your node_modules
            try:
                if os.path.islink(link):
                    os.unlink(link)  # only on posix: on Windows, llmproof's links are junctions, not symbolic links
                else:
                    os.rmdir(link)  # a junction is removed like an empty folder, its target untouched
            except OSError:
                pass  # remove_tree removes a link it meets without ever following it
        self.links = []
        if self._lock is not None:
            self._lock.close()
            self._lock = None
        if self.keep:
            return []
        return _remove_workspace(self.dir)


def default_memory_mb() -> int:
    """Half this machine's memory, at least 2 GB: the cap for a process that calls your code."""
    from ._harness import _physical_memory
    return max(2048, _physical_memory() // 2 // 2**20)
