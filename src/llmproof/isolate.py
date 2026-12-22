"""--isolate: the code a check runs goes into the system's own sandbox.

Without it, llmproof stops accidents (sandbox.py): a stray request, a file written where the code runs. Code that
is written to get around that still can: it opens its own connections, or writes to your files. Under --isolate,
every process that runs your code, and everything that process starts:

- has no network at all: not other machines, and not this machine's own programs either;
- writes only inside the check's workspace, where it also has an empty home folder of its own;
- reads the system's folders, your project, and the Python, Node or Go it runs on, but not the rest of your home
  folder: SSH keys, cloud credentials and browser profiles are out of its reach.

Linux: bubblewrap, the sandbox Flatpak uses, with namespaces of its own (network, processes, IPC, users) and a root
folder holding only the system's folders and those above. Windows: an AppContainer, Windows' own sandbox for apps,
given no capabilities, so it has no network, and reads only the folders granted to it. Each folder is granted once,
read-only, by one entry for llmproof's AppContainer in its permissions; `llmproof clean` takes them back. macOS has
no sandbox llmproof can use yet: there, --isolate stops the check and says so.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

NAME = "llmproof.isolate"  # the AppContainer's name (Windows); its SID follows from the name
_SYSTEM = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/etc", "/opt", "/nix", "/sys")
_NIXOS = "/run/current-system"  # NixOS keeps its programs here, and PATH points into it
_PROXIES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


class Unavailable(Exception):
    """--isolate can't be kept here: why, and what to do instead."""


def mechanism() -> str:
    """The sandbox this system gives llmproof: "bubblewrap" (Linux) or "AppContainer" (Windows). Raises Unavailable
    on other systems, and on Linux without bubblewrap."""
    if sys.platform == "win32":  # only on windows
        return "AppContainer"
    if sys.platform.startswith("linux"):
        if shutil.which("bwrap"):
            return "bubblewrap"
        raise Unavailable("--isolate needs bubblewrap, the sandbox Flatpak uses: install the bubblewrap package "
                          "(sudo apt install bubblewrap, or sudo dnf install bubblewrap) and run llmproof again")
    raise Unavailable(f"--isolate has no sandbox it can use on this system ({sys.platform}) yet: check code you "
                      "don't trust in a container, or in a CI job that has no secrets")


def trouble(output: str) -> str:
    """What to tell you when the sandbox could not start a process: ``output`` is what it printed."""
    text = " ".join(output.split())[-600:] or "no output"
    if "bwrap" in output:
        return (f"bubblewrap could not start its sandbox here ({text}). It needs unprivileged user namespaces, which a "
                "container usually turns off, and which AppArmor turns off on Ubuntu 23.10 and later for programs "
                "without a profile of their own (kernel.apparmor_restrict_unprivileged_userns)")
    return f"llmproof could not start your code in its sandbox: {text}"


def _inside(path: str, folder: str) -> bool:
    path, folder = os.path.normcase(path), os.path.normcase(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _venv_home(config: Path) -> str | None:
    """The folder of a virtual environment's base Python (``home`` in its pyvenv.cfg)."""
    try:
        lines = config.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        key, sep, value = line.partition("=")
        if sep and key.strip().lower() == "home" and value.strip():
            return value.strip()
    return None


def roots(program: str, search: str | None = None) -> list[Path]:
    """The folders a program runs from: the one its bin/ or Scripts/ folder is in, the same for the file a link
    points to, and a virtual environment's base Python."""
    found: list[Path] = []
    where = program if os.path.dirname(program) else shutil.which(program, path=search)
    if not where:
        return found
    for exe in dict.fromkeys((os.path.abspath(where), os.path.realpath(where))):
        folder = Path(exe).parent
        root = folder.parent if folder.name.lower() in ("bin", "scripts") else folder
        found.append(root)
        home = _venv_home(root / "pyvenv.cfg")
        if home:
            for base in dict.fromkeys((home, os.path.realpath(home))):
                path = Path(base)
                found.append(path.parent if path.name.lower() == "bin" else path)
    return found


def in_box(program: str, search: str | None = None, cwd=None) -> str:
    """The path ``program`` has in the box, where the folders it runs from are where they really are: its folder
    resolved, links and '..' and all, the file itself not. A path through a link, or a '..' through a folder the box
    doesn't hold, named nothing there: bubblewrap couldn't start Python run as ../../venv/bin/python, as a source
    archive's tests are run (v0.2.0rc1's release run). A virtual environment's python is a link to the base Python,
    which, run by its own name, would leave the environment."""
    where = program if os.path.dirname(program) else shutil.which(program, path=search)
    if not where:
        return program
    where = os.path.join(os.fspath(cwd), where) if cwd is not None and not os.path.isabs(where) else where
    return os.path.join(os.path.realpath(os.path.dirname(os.path.abspath(where))), os.path.basename(where))


def _go_modules() -> str | None:
    """Your Go module cache, read where you keep it: the box gives Go a home of its own, where it would look first."""
    cache = os.environ.get("GOMODCACHE")
    if not cache:
        gopath = (os.environ.get("GOPATH") or "").split(os.pathsep)[0] or str(Path.home() / "go")
        cache = os.path.join(gopath, "pkg", "mod")
    return cache if os.path.isdir(cache) else None


def bwrap_args(bwrap: str, workspace: str, reads: list[str], cwd: str, cmd: list[str]) -> list[str]:
    """bubblewrap's command line for ``cmd``. New namespaces for everything (network: only a loopback of its own;
    processes; IPC; users), ended with llmproof, in a session of its own (no terminal to type into). Its root holds
    the system's folders read-only, a /dev, /proc and /tmp of its own, then ``reads`` read-only, then the workspace,
    the one folder it may write to. Your home folder, /run (D-Bus, the Docker socket, agents' sockets), /var and
    /mnt are not there at all."""
    args = [bwrap, "--unshare-all", "--die-with-parent", "--new-session"]
    for top in _SYSTEM:
        if os.path.islink(top):
            args += ["--symlink", os.readlink(top), top]
        elif os.path.isdir(top):
            args += ["--ro-bind", top, top]
    # Bandit's B108 takes these for temporary files written in the open: they are where bubblewrap puts empty
    # folders of the box's own, which nothing outside it sees
    args += ["--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--tmpfs", "/var/tmp"]  # nosec B108
    if os.path.isdir(_NIXOS):
        args += ["--ro-bind", _NIXOS, _NIXOS]
    system = [top for top in _SYSTEM if os.path.isdir(top) and not os.path.islink(top)]
    for path in reads:
        if not any(_inside(path, top) for top in system):
            args += ["--ro-bind", path, path]
    return args + ["--bind", workspace, workspace, "--chdir", cwd, "--", *cmd]


class Box:
    """One check's sandbox: its workspace, the only folder its processes may write to (their home folder is there
    too), and your project, which they may read."""

    def __init__(self, workspace: Path, project: Path | None = None):
        self.kind = mechanism()
        self.workspace = os.path.realpath(workspace)
        self.project = os.path.realpath(project) if project else None
        self.home = os.path.join(self.workspace, "home")
        self._granted: set[str] = set()
        self._lock = threading.Lock()
        self._bwrap = shutil.which("bwrap") or "bwrap"
        if self.kind == "AppContainer":  # only on windows
            self._sid = _profile()  # only on windows
            _grant(self.workspace, self._sid, _FULL, lasting=False)  # only on windows: before anything is in it
        os.makedirs(self.home, exist_ok=True)

    def adjust(self, env: dict) -> None:
        """The environment of a process in the box: a home folder of its own, Go's build cache in the workspace, and
        your Go module cache read where it is. On Windows also no proxy on this machine: an AppContainer can't reach
        this machine's own programs, and a request sent there would wait for its time limit, where one sent out fails
        at once."""
        home = self.home
        env.update(HOME=home, XDG_CONFIG_HOME=os.path.join(home, ".config"),
                   XDG_CACHE_HOME=os.path.join(home, ".cache"), XDG_DATA_HOME=os.path.join(home, ".local", "share"),
                   XDG_STATE_HOME=os.path.join(home, ".local", "state"),
                   GOCACHE=os.path.join(self.workspace, "go-cache"))
        env.pop("XDG_RUNTIME_DIR", None)  # D-Bus and agents' sockets: not in the box
        modules = _go_modules()
        if modules:
            env["GOMODCACHE"] = modules
        if self.kind == "AppContainer":  # only on windows
            env.update(USERPROFILE=home, APPDATA=os.path.join(home, "AppData", "Roaming"),  # only on windows
                       LOCALAPPDATA=os.path.join(home, "AppData", "Local"))
            for name in _PROXIES:  # only on windows
                env.pop(name, None)

    def reads(self, cmd: list[str], env: dict, cwd) -> list[str]:
        """The folders a process may read besides the system's: your project, the folders its program runs from, the
        folders on PYTHONPATH and NODE_PATH, Go's module cache, and the folder it starts in. Never the workspace (it
        may write there) nor the root of a drive."""
        found: list = [self.project] if self.project else []
        found += roots(cmd[0], env.get("PATH"))
        for name in ("PYTHONPATH", "NODE_PATH"):
            found += [p for p in (env.get(name) or "").split(os.pathsep) if p]
        found += [env.get("GOMODCACHE"), cwd]
        keep: list[str] = []
        for path in found:
            if not path:
                continue
            real = os.path.realpath(path)
            if os.path.exists(real) and os.path.dirname(real) != real and not _inside(real, self.workspace) and \
                    real not in keep:
                keep.append(real)
        return keep

    def command(self, cmd: list[str], cwd, env: dict) -> list[str]:
        """``cmd`` run in the box (Linux): bubblewrap's command line, its program named as the box has it."""
        cmd = [in_box(cmd[0], env.get("PATH"), cwd), *cmd[1:]]
        return bwrap_args(self._bwrap, self.workspace, self.reads(cmd, env, cwd), os.path.realpath(cwd), cmd)

    def allow(self, cmd: list[str], cwd, env: dict) -> None:  # only on windows
        """Let the AppContainer read the folders ``cmd`` reads (Windows), once each: before its time starts."""
        with self._lock:
            for path in self.reads(cmd, env, cwd):
                if path not in self._granted:
                    _grant(path, self._sid, _READ)
                    self._granted.add(path)

    def start(self, cmd: list[str], cwd, env: dict):  # only on windows
        """``cmd`` started in the AppContainer, suspended: put it in its job object, then resume() it (Windows). Node
        is told to keep the paths it loads as they are given: to resolve one it reads each folder's details from the
        drive's root down, and the root's are not the AppContainer's to read."""
        if os.path.basename(cmd[0]).lower() in ("node", "node.exe"):
            cmd = [cmd[0], "--preserve-symlinks", "--preserve-symlinks-main", *cmd[1:]]
        try:
            return _start(cmd, str(cwd), env, self._sid)
        except FileNotFoundError:  # the profile is gone: `llmproof clean` ran meanwhile, from another process
            self._sid = _profile(again=True)  # made again, under the same name and so the same SID and folder rights
            return _start(cmd, str(cwd), env, self._sid)


# Windows: the AppContainer, the folders granted to it, and its processes.

_READ = 0x1200A9  # FILE_GENERIC_READ | FILE_GENERIC_EXECUTE
_FULL = 0x1F01FF  # FILE_ALL_ACCESS
_GENERIC = ((0x80000000, 0x120089), (0x40000000, 0x120116), (0x20000000, 0x1200A0), (0x10000000, 0x1F01FF))
_INHERIT = 0x3  # OBJECT_INHERIT_ACE | CONTAINER_INHERIT_ACE
_INHERIT_ONLY = 0x8
_EVERY_APP = "S-1-15-2-1"  # ALL APPLICATION PACKAGES: what every AppContainer may read (C:\Windows, Program Files)
_api = None
_sid = None  # llmproof's AppContainer, once this process has looked it up
_api_lock = threading.Lock()


def _windows():  # only on windows
    """Windows' functions for AppContainers and permissions, typed once."""
    global _api
    with _api_lock:
        if _api is not None:
            return _api
        import ctypes
        from ctypes import wintypes as wt

        class SecurityCapabilities(ctypes.Structure):
            _fields_ = [("sid", ctypes.c_void_p), ("capabilities", ctypes.c_void_p), ("count", wt.DWORD),
                        ("reserved", wt.DWORD)]

        class StartupInfo(ctypes.Structure):
            _fields_ = [("cb", wt.DWORD), ("reserved", wt.LPWSTR), ("desktop", wt.LPWSTR), ("title", wt.LPWSTR),
                        ("x", wt.DWORD), ("y", wt.DWORD), ("width", wt.DWORD), ("height", wt.DWORD),
                        ("columns", wt.DWORD), ("rows", wt.DWORD), ("fill", wt.DWORD), ("flags", wt.DWORD),
                        ("show", wt.WORD), ("reserved2", wt.WORD), ("reserved3", ctypes.c_void_p),
                        ("stdin", wt.HANDLE), ("stdout", wt.HANDLE), ("stderr", wt.HANDLE)]

        class StartupInfoEx(ctypes.Structure):
            _fields_ = [("info", StartupInfo), ("attributes", ctypes.c_void_p)]

        class ProcessInformation(ctypes.Structure):
            _fields_ = [("process", wt.HANDLE), ("thread", wt.HANDLE), ("pid", wt.DWORD), ("tid", wt.DWORD)]

        class Trustee(ctypes.Structure):
            _fields_ = [("multiple", ctypes.c_void_p), ("operation", ctypes.c_int), ("form", ctypes.c_int),
                        ("type", ctypes.c_int), ("name", ctypes.c_void_p)]

        class ExplicitAccess(ctypes.Structure):
            _fields_ = [("permissions", wt.DWORD), ("mode", ctypes.c_int), ("inheritance", wt.DWORD),
                        ("trustee", Trustee)]

        class Acl(ctypes.Structure):
            _fields_ = [("revision", ctypes.c_ubyte), ("sbz1", ctypes.c_ubyte), ("size", wt.WORD),
                        ("count", wt.WORD), ("sbz2", wt.WORD)]

        class Ace(ctypes.Structure):
            _fields_ = [("type", ctypes.c_ubyte), ("flags", ctypes.c_ubyte), ("size", wt.WORD), ("mask", wt.DWORD)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        env = ctypes.WinDLL("userenv", use_last_error=True)
        sid_out = ctypes.POINTER(ctypes.c_void_p)
        env.CreateAppContainerProfile.argtypes = [wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, ctypes.c_void_p, wt.DWORD,
                                                  sid_out]
        env.CreateAppContainerProfile.restype = ctypes.c_long
        env.DeriveAppContainerSidFromAppContainerName.argtypes = [wt.LPCWSTR, sid_out]
        env.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long
        env.DeleteAppContainerProfile.argtypes = [wt.LPCWSTR]
        env.DeleteAppContainerProfile.restype = ctypes.c_long
        adv.ConvertStringSidToSidW.argtypes = [wt.LPCWSTR, sid_out]
        adv.EqualSid.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        adv.GetNamedSecurityInfoW.argtypes = [wt.LPCWSTR, ctypes.c_int, wt.DWORD, ctypes.c_void_p, ctypes.c_void_p,
                                              ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p,
                                              ctypes.POINTER(ctypes.c_void_p)]
        adv.GetNamedSecurityInfoW.restype = wt.DWORD
        adv.SetNamedSecurityInfoW.argtypes = [wt.LPWSTR, ctypes.c_int, wt.DWORD, ctypes.c_void_p, ctypes.c_void_p,
                                              ctypes.c_void_p, ctypes.c_void_p]
        adv.SetNamedSecurityInfoW.restype = wt.DWORD
        adv.SetEntriesInAclW.argtypes = [wt.ULONG, ctypes.POINTER(ExplicitAccess), ctypes.c_void_p,
                                         ctypes.POINTER(ctypes.c_void_p)]
        adv.SetEntriesInAclW.restype = wt.DWORD
        adv.GetAce.argtypes = [ctypes.c_void_p, wt.DWORD, ctypes.POINTER(ctypes.c_void_p)]
        adv.FreeSid.argtypes = [ctypes.c_void_p]
        k32.LocalFree.argtypes = [ctypes.c_void_p]
        k32.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, wt.DWORD, wt.DWORD,
                                                          ctypes.POINTER(ctypes.c_size_t)]
        k32.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, wt.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                                                  ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
        k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
        k32.CreateProcessW.argtypes = [wt.LPCWSTR, wt.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wt.BOOL, wt.DWORD,
                                       ctypes.c_void_p, wt.LPCWSTR, ctypes.POINTER(StartupInfoEx),
                                       ctypes.POINTER(ProcessInformation)]
        k32.ResumeThread.argtypes = [wt.HANDLE]
        k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
        k32.WaitForSingleObject.restype = wt.DWORD
        k32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
        k32.TerminateProcess.argtypes = [wt.HANDLE, ctypes.c_uint]
        k32.CloseHandle.argtypes = [wt.HANDLE]
        _api = type("WindowsApi", (), dict(
            ctypes=ctypes, wt=wt, k32=k32, adv=adv, env=env, SecurityCapabilities=SecurityCapabilities,
            StartupInfoEx=StartupInfoEx, ProcessInformation=ProcessInformation, Trustee=Trustee,
            ExplicitAccess=ExplicitAccess, Acl=Acl, Ace=Ace))
        return _api


def _profile(again: bool = False):  # only on windows
    """llmproof's AppContainer SID, its profile made the first time (Windows starts no process in an AppContainer that
    has none). Looked up once, and kept as long as the process: every run of every check uses it. ``again``: made
    again, as a run found it gone."""
    global _sid
    api = _windows()
    with _api_lock:
        if _sid is not None and not again:
            return _sid
        sid = api.ctypes.c_void_p()
        made = api.env.CreateAppContainerProfile(NAME, "llmproof", "Runs code that llmproof checks, with no network",
                                                 None, 0, api.ctypes.byref(sid))
        if made != 0 and api.env.DeriveAppContainerSidFromAppContainerName(NAME, api.ctypes.byref(sid)) != 0:
            raise Unavailable(f"Windows made no AppContainer for llmproof (error {made & 0xFFFFFFFF:#x})")
        _sid = sid
        return sid


def _specific(mask: int) -> int:
    """An access mask with generic rights (GENERIC_READ ...) written as the file rights they stand for."""
    for generic, rights in _GENERIC:
        if mask & generic:
            mask = (mask & ~generic) | rights
    return mask


def _can(path: str, sids: list, need: int) -> bool:  # only on windows
    """Whether ``path``'s permissions already let one of ``sids`` do ``need``, to it and everything in it."""
    api = _windows()
    ctypes = api.ctypes
    dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    if api.adv.GetNamedSecurityInfoW(path, 1, 4, None, None, ctypes.byref(dacl), None, ctypes.byref(descriptor)):
        return False  # SE_FILE_OBJECT, DACL_SECURITY_INFORMATION; unreadable: grant it
    try:
        if not dacl.value:
            return True  # no DACL at all: everyone may do anything
        itself = inherited = False
        for index in range(api.Acl.from_address(dacl.value).count):
            ace = ctypes.c_void_p()
            if not api.adv.GetAce(dacl, index, ctypes.byref(ace)):
                continue
            header = api.Ace.from_address(ace.value)
            if header.type != 0 or _specific(header.mask) & need != need:  # ACCESS_ALLOWED_ACE_TYPE
                continue
            if not any(api.adv.EqualSid(ace.value + 8, sid) for sid in sids):
                continue
            itself = itself or not header.flags & _INHERIT_ONLY
            inherited = inherited or header.flags & _INHERIT == _INHERIT
        return itself and inherited
    finally:
        api.k32.LocalFree(descriptor)


def _grant(path: str, sid, mask: int, lasting: bool = True) -> None:  # only on windows
    """Let the AppContainer do ``mask`` to ``path`` and everything in it, unless it already may. Windows passes the
    entry on to every file inside, which takes a while for a big folder: only the first time. A folder you can't
    change the permissions of is left as it is; a run that needs it fails, and says why. A ``lasting`` folder (not a
    workspace, which goes with its check) is listed for `llmproof clean`."""
    api = _windows()
    ctypes = api.ctypes
    every = ctypes.c_void_p()
    api.adv.ConvertStringSidToSidW(_EVERY_APP, ctypes.byref(every))
    try:
        if _can(path, [sid, every], mask):
            return
    finally:
        api.k32.LocalFree(every)
    dacl, descriptor, updated = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    if api.adv.GetNamedSecurityInfoW(path, 1, 4, None, None, ctypes.byref(dacl), None, ctypes.byref(descriptor)):
        return
    try:
        entry = api.ExplicitAccess(mask, 1, _INHERIT, api.Trustee(None, 0, 0, 5, sid))  # GRANT_ACCESS, by SID
        if api.adv.SetEntriesInAclW(1, ctypes.byref(entry), dacl, ctypes.byref(updated)):
            return
        if api.adv.SetNamedSecurityInfoW(path, 1, 4, None, None, updated, None) == 0 and lasting:
            _record(path)
    finally:
        api.k32.LocalFree(updated)
        api.k32.LocalFree(descriptor)


def _ledger() -> Path:
    """Where the folders granted to the AppContainer are listed, so `llmproof clean` can take each one back."""
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "llmproof" / "isolate-grants.txt"


def _record(path: str) -> None:
    ledger = _ledger()
    try:
        ledger.parent.mkdir(parents=True, exist_ok=True)
        with open(ledger, "a", encoding="utf-8") as fh:
            fh.write(path + "\n")
    except OSError:
        pass  # only `llmproof clean` needs it


def forget() -> list[str]:  # only on windows
    """Take back what --isolate gave its AppContainer on this machine (Windows): its entry in the permissions of each
    folder granted to it, and its profile. Returns those folders. Nothing to do elsewhere."""
    global _sid
    if sys.platform != "win32" or not _ledger().exists():
        return []
    api = _windows()
    ctypes = api.ctypes
    folders = list(dict.fromkeys(_ledger().read_text(encoding="utf-8").splitlines()))
    sid = ctypes.c_void_p()
    if api.env.DeriveAppContainerSidFromAppContainerName(NAME, ctypes.byref(sid)) != 0:
        return []
    taken = []
    try:
        for path in [f for f in folders if f]:
            dacl, descriptor, updated = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
            if api.adv.GetNamedSecurityInfoW(path, 1, 4, None, None, ctypes.byref(dacl), None,
                                             ctypes.byref(descriptor)):
                continue  # gone, or no longer yours
            try:
                entry = api.ExplicitAccess(0, 4, _INHERIT, api.Trustee(None, 0, 0, 5, sid))  # REVOKE_ACCESS
                if api.adv.SetEntriesInAclW(1, ctypes.byref(entry), dacl, ctypes.byref(updated)) == 0 and \
                        api.adv.SetNamedSecurityInfoW(path, 1, 4, None, None, updated, None) == 0:
                    taken.append(path)
            finally:
                api.k32.LocalFree(updated)
                api.k32.LocalFree(descriptor)
    finally:
        api.adv.FreeSid(sid)
    api.env.DeleteAppContainerProfile(NAME)
    with _api_lock:
        _sid = None  # a later run in this process makes the profile again
    try:
        _ledger().unlink()
    except OSError:
        pass
    return taken


class _Process:  # only on windows
    """A process started in the AppContainer, with what sandbox.run asks of a subprocess.Popen."""

    def __init__(self, args, handle: int, thread: int, pid: int, stdout):
        self.args, self._handle, self._thread, self.pid, self.stdout = args, handle, thread, pid, stdout
        self.returncode: int | None = None

    def resume(self) -> None:
        api = _windows()
        api.k32.ResumeThread(self._thread)
        api.k32.CloseHandle(self._thread)
        self._thread = 0

    def _ended(self, milliseconds: int) -> bool:
        api = _windows()
        if self.returncode is None and api.k32.WaitForSingleObject(self._handle, milliseconds) == 0:
            code = api.wt.DWORD()
            api.k32.GetExitCodeProcess(self._handle, api.ctypes.byref(code))
            self.returncode = code.value
        return self.returncode is not None

    def poll(self):
        self._ended(0)
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        if not self._ended(0xFFFFFFFF if timeout is None else max(0, int(timeout * 1000))):
            raise subprocess.TimeoutExpired(self.args, timeout or 0)
        assert self.returncode is not None
        return self.returncode

    def kill(self) -> None:
        if self.returncode is None:
            _windows().k32.TerminateProcess(self._handle, 1)

    def close(self) -> None:
        api = _windows()
        for name in ("_thread", "_handle"):
            if getattr(self, name):
                api.k32.CloseHandle(getattr(self, name))
                setattr(self, name, 0)

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:  # noqa: BLE001 (the interpreter may be shutting down)
            pass


def _start(cmd: list[str], cwd: str, env: dict, sid) -> _Process:  # only on windows
    """Start ``cmd`` in the AppContainer with no capabilities, suspended, its output (both streams) in a pipe and its
    input empty. It inherits those two handles and no other."""
    if sys.platform != "win32":  # tells mypy on other systems that the rest is Windows only
        raise Unavailable("an AppContainer is a Windows sandbox")
    import msvcrt

    api = _windows()
    ctypes, k32 = api.ctypes, api.k32
    capabilities = api.SecurityCapabilities(sid, None, 0, 0)
    size = ctypes.c_size_t()
    k32.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(size))
    attributes = ctypes.create_string_buffer(size.value)
    if not k32.InitializeProcThreadAttributeList(attributes, 2, 0, ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    read, write = os.pipe()
    empty = os.open(os.devnull, os.O_RDONLY)
    try:
        out, nothing = msvcrt.get_osfhandle(write), msvcrt.get_osfhandle(empty)
        os.set_handle_inheritable(out, True)
        os.set_handle_inheritable(nothing, True)
        handles = (api.wt.HANDLE * 2)(out, nothing)
        if not (k32.UpdateProcThreadAttribute(attributes, 0, 0x20009, ctypes.byref(capabilities),
                                              ctypes.sizeof(capabilities), None, None) and
                k32.UpdateProcThreadAttribute(attributes, 0, 0x20002, handles, ctypes.sizeof(handles), None, None)):
            raise ctypes.WinError(ctypes.get_last_error())  # SECURITY_CAPABILITIES, HANDLE_LIST
        info = api.StartupInfoEx()
        info.info.cb = ctypes.sizeof(api.StartupInfoEx)
        info.info.flags = 0x100  # STARTF_USESTDHANDLES
        info.info.stdin, info.info.stdout, info.info.stderr = nothing, out, out
        info.attributes = ctypes.cast(attributes, ctypes.c_void_p)
        block = "".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda item: item[0].upper())) + "\0"
        process = api.ProcessInformation()
        # EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | CREATE_SUSPENDED | CREATE_NEW_PROCESS_GROUP
        if not k32.CreateProcessW(None, ctypes.create_unicode_buffer(subprocess.list2cmdline(cmd)), None, None, True,
                                  0x80000 | 0x400 | 0x4 | 0x200, ctypes.create_unicode_buffer(block, len(block)),
                                  cwd, ctypes.byref(info), ctypes.byref(process)):
            raise ctypes.WinError(ctypes.get_last_error())
    except BaseException:
        os.close(read)
        raise
    finally:
        os.close(write)
        os.close(empty)
        k32.DeleteProcThreadAttributeList(attributes)
    return _Process(cmd, process.process, process.thread, process.pid, os.fdopen(read, "rb"))
