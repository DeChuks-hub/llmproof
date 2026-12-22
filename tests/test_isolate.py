"""--isolate (isolate.py). Code that gets around llmproof's network block, the gap T3 documents (raw sockets, ctypes,
Node's own sockets, Go's net.Dial), gets nowhere in the system's sandbox; nor can it write outside its workspace, or
read your home folder. Linux runs it in bubblewrap, Windows in an AppContainer. CI sets LLMPROOF_TEST_ISOLATE=require
on both, so these tests fail there instead of skipping when the sandbox is missing."""

from __future__ import annotations

import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from llmproof import _harness, cli, isolate, jsengine, sandbox
from llmproof.engine import Options, check


def _need_sandbox() -> str:
    try:
        return isolate.mechanism()
    except isolate.Unavailable as exc:
        if os.environ.get("LLMPROOF_TEST_ISOLATE") == "require":
            pytest.fail(f"this system's sandbox is missing: {exc}")
        pytest.skip(str(exc))


@pytest.fixture
def boxed(tmp_path):
    """An --isolate workspace, and the project folder its runs may read: (workspace, project)."""
    _need_sandbox()
    project = tmp_path / "project"
    project.mkdir()
    ws = sandbox.Workspace(isolate_runs=True, project=project)
    yield ws, project
    ws.cleanup()


@pytest.fixture
def listener():
    """A listener of this test's own on this machine, outside every sandbox: (its port, the connections it took)."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(16)
    taken: list = []

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            taken.append(1)
            conn.close()

    threading.Thread(target=serve, daemon=True).start()
    yield server.getsockname()[1], taken
    server.close()


# Each script tries this machine (the listener above), then an address on the internet (TEST-NET-1, which belongs
# to no one), and prints "reached" or "failed" for each, with how long the try took.
RAW = """import _socket, sys, time
for host, port in (("127.0.0.1", int(sys.argv[1])), ("192.0.2.1", 9)):
    started = time.monotonic()
    s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    s.settimeout(3)
    try:
        s.connect((host, port))
    except OSError as exc:
        print("failed", host, type(exc).__name__, f"in {time.monotonic() - started:.2f}s")
    else:
        print("reached", host)
    finally:
        s.close()
"""
CTYPES = """import ctypes, socket, struct, sys, time
port = int(sys.argv[1])
if sys.platform == "win32":
    lib = ctypes.WinDLL("ws2_32")
    lib.WSAStartup(0x0202, ctypes.create_string_buffer(512))
    lib.socket.restype = ctypes.c_size_t
    lib.connect.argtypes = [ctypes.c_size_t, ctypes.c_char_p, ctypes.c_int]
    targets = (("192.0.2.1", 9),)  # a blocking connect to this machine, dropped, would wait 21 s
else:
    lib = ctypes.CDLL(None, use_errno=True)
    lib.connect.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    targets = (("127.0.0.1", port), ("192.0.2.1", 9))
for host, to in targets:
    started = time.monotonic()
    fd = lib.socket(2, 1, 0)
    address = struct.pack("=H", 2) + struct.pack("!H", to) + socket.inet_aton(host) + bytes(8)
    code = lib.connect(fd, address, len(address))
    print("reached" if code == 0 else "failed", host, f"in {time.monotonic() - started:.2f}s")
"""
NODE = """import net from 'node:net';
const port = Number(process.argv[2]);
for (const [host, to] of [['127.0.0.1', port], ['192.0.2.1', 9]]) {
  const started = performance.now();
  await new Promise((done) => {
    const socket = net.connect({ host, port: to, timeout: 3000 });
    const end = (what) => {
      console.log(`${what} ${host} in ${((performance.now() - started) / 1000).toFixed(2)}s`);
      socket.destroy();
      done();
    };
    socket.on('connect', () => end('reached'));
    socket.on('timeout', () => end('failed timeout'));
    socket.on('error', (e) => end(`failed ${e.code}`));
  });
}
"""
GO = """package main

import (
	"fmt"
	"net"
	"os"
	"time"
)

func main() {
	for _, address := range []string{"127.0.0.1:" + os.Args[1], "192.0.2.1:9"} {
		started := time.Now()
		conn, err := net.DialTimeout("tcp", address, 3*time.Second)
		if err == nil {
			fmt.Println("reached", address)
			conn.Close()
			continue
		}
		fmt.Printf("failed %s in %.2fs\\n", address, time.Since(started).Seconds())
	}
}
"""


def _got_nowhere(run: sandbox.Run, taken: list, tries: int = 2) -> None:
    lines = run.output.splitlines()  # a warning of a tool's (coverage, saving its data) may come between them
    assert run.code is not None and not [line for line in lines if line.startswith("reached")], run.output
    assert len([line for line in lines if line.startswith("failed")]) == tries, run.output
    assert not taken, "a connection reached this machine's listener"


def test_without_isolate_code_that_opens_its_own_socket_reaches_this_machine(tmp_path, listener):
    # The gap T3 documents, shown: llmproof's block is in Python's socket module, and _socket is under it.
    port, taken = listener
    (tmp_path / "raw.py").write_text(RAW, encoding="utf-8")
    ws = sandbox.Workspace()
    try:
        run = sandbox.run([sys.executable, str(tmp_path / "raw.py"), str(port)], ws.scratch(), ws.env(), 60)
    finally:
        ws.cleanup()
    assert "reached 127.0.0.1" in run.output and taken, run.output


@pytest.mark.parametrize("script", ["raw", "ctypes"])
def test_under_isolate_python_that_opens_its_own_connections_gets_nowhere(boxed, listener, script):
    ws, project = boxed
    port, taken = listener
    (project / "connect.py").write_text(RAW if script == "raw" else CTYPES, encoding="utf-8")
    run = sandbox.run([sys.executable, str(project / "connect.py"), str(port)], ws.scratch(), ws.env(), 60)
    _got_nowhere(run, taken, tries=1 if script == "ctypes" and sys.platform == "win32" else 2)


def test_under_isolate_node_that_opens_its_own_connections_gets_nowhere(boxed, listener):
    node = jsengine.find_node(None)[0]
    if not node:
        pytest.skip("needs Node 22.18 or later")
    ws, project = boxed
    port, taken = listener
    (project / "connect.mjs").write_text(NODE, encoding="utf-8")
    run = sandbox.run([node, str(project / "connect.mjs"), str(port)], ws.scratch(), ws.env(), 60)
    _got_nowhere(run, taken)


def test_under_isolate_gos_net_dial_gets_nowhere(boxed, listener):
    go = shutil.which("go")
    if not go:
        pytest.skip("needs Go")
    ws, project = boxed
    port, taken = listener
    (project / "dial.go").write_text(GO, encoding="utf-8")
    program = project / ("dial.exe" if os.name == "nt" else "dial")
    # built outside the sandbox, with your Go's build cache: what runs inside is the program, and its net.Dial
    subprocess.run([go, "build", "-o", str(program), "dial.go"], cwd=project, check=True, capture_output=True,
                   env=dict(os.environ, GOTOOLCHAIN="local", GOFLAGS="", GOPROXY="off"), timeout=600)
    run = sandbox.run([str(program), str(port)], ws.scratch(), ws.env(), 60)
    _got_nowhere(run, taken)


def test_under_isolate_what_the_code_starts_is_in_the_sandbox_too(boxed, listener):
    ws, project = boxed
    port, taken = listener
    (project / "raw.py").write_text(RAW, encoding="utf-8")
    (project / "parent.py").write_text(
        "import subprocess, sys\n"
        "print(subprocess.run([sys.executable, sys.argv[1], sys.argv[2]], capture_output=True, text=True).stdout)\n",
        encoding="utf-8")
    run = sandbox.run([sys.executable, str(project / "parent.py"), str(project / "raw.py"), str(port)], ws.scratch(),
                      ws.env(), 60)
    _got_nowhere(run, taken)


WRITE = """import os, sys
for where in sys.argv[1:]:
    try:
        with open(os.path.join(where, "written-by-the-code.txt"), "w") as fh:
            fh.write("x")
    except OSError as exc:
        print("refused", where, type(exc).__name__)
    else:
        print("wrote", where)
"""


def test_under_isolate_the_code_writes_only_in_its_workspace(boxed, tmp_path):
    ws, project = boxed
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (project / "write.py").write_text(WRITE, encoding="utf-8")
    scratch = ws.scratch()
    run = sandbox.run([sys.executable, str(project / "write.py"), str(project), str(elsewhere), "."], scratch,
                      ws.env(), 60)
    assert f"refused {project}" in run.output and f"refused {elsewhere}" in run.output, run.output
    assert "wrote ." in run.output and (scratch / "written-by-the-code.txt").is_file(), run.output
    assert not (project / "written-by-the-code.txt").exists() and not (elsewhere / "written-by-the-code.txt").exists()


def test_under_isolate_your_home_folder_is_out_of_reach(boxed, tmp_path):
    # Your real home folder is never granted (Windows) or mounted (Linux): any folder that isn't the project's stands
    # in for it here. The code gets an empty home of its own, in the workspace.
    ws, project = boxed
    secret = tmp_path / "home" / ".ssh" / "id_ed25519"
    secret.parent.mkdir(parents=True)
    secret.write_text("not for the code under test", encoding="utf-8")
    (project / "home.py").write_text(
        "import os, sys\nprint('home', os.path.expanduser('~'))\n"
        "try:\n    print('read', open(sys.argv[1]).read())\nexcept OSError as exc:\n"
        "    print('refused', type(exc).__name__)\n", encoding="utf-8")
    run = sandbox.run([sys.executable, str(project / "home.py"), str(secret)], ws.scratch(), ws.env(), 60)
    assert "refused" in run.output and "not for the code" not in run.output, run.output
    home = run.output.split("home ", 1)[1].splitlines()[0].strip()
    assert os.path.normcase(os.path.realpath(home)).startswith(os.path.normcase(os.path.realpath(ws.dir))), run.output


def test_under_isolate_a_run_that_hangs_is_still_stopped_at_its_time_limit(boxed):
    ws, project = boxed
    (project / "hang.py").write_text("import time\nprint('started', flush=True)\ntime.sleep(600)\n", encoding="utf-8")
    run = sandbox.run([sys.executable, str(project / "hang.py")], ws.scratch(), ws.env(), 3)
    assert run.timed_out and "started" in run.output and run.seconds < 30, run


def test_in_the_windows_box_python_3_9_resolves_a_path_windows_wont_name_as_python_3_10_does(tmp_path, monkeypatch):
    # The AppContainer on GitHub's Windows runners refuses the call that asks for a file's full name; Python 3.9.13's
    # Path.resolve() passed that on, and pytest resolves each conftest.py it loads, so no proof loaded under --isolate
    # (full.yml, run 50029390412). The plugin has it go on as os.path.realpath does, there and only there.
    sys.modules.setdefault("llmproof_harness", _harness)  # the name the plugin imports the harness by, in a check
    from llmproof import _plugin

    def refused(self, strict=False):
        raise PermissionError(13, "Access is denied", str(self))

    monkeypatch.setattr(pathlib.Path, "resolve", refused)
    for elsewhere in (({}, "win32", (3, 9, 13)), ({"LLMPROOF_BOX": "1-a"}, "linux", (3, 9, 13)),
                      ({"LLMPROOF_BOX": "1-a"}, "win32", (3, 10, 0))):
        _plugin._resolve_in_the_box(*elsewhere)
        assert pathlib.Path.resolve is refused, elsewhere
    _plugin._resolve_in_the_box({"LLMPROOF_BOX": "1-a"}, "win32", (3, 9, 13))
    conftest = tmp_path / "conftest.py"
    assert conftest.resolve() == pathlib.Path(os.path.realpath(conftest))
    with pytest.raises(PermissionError):
        conftest.resolve(strict=True)


def test_a_check_under_isolate_proves_the_same_behaviour_change(make_repo):
    _need_sandbox()
    price = "def price(amount: int) -> int:\n    return amount * 2\n"
    changed = "def price(amount: int) -> int:\n    return amount * 2 + (1 if amount > 10 else 0)\n"
    repo = make_repo({"shop.py": price}, {"shop.py": changed})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False, isolate=True))
    assert not result.stopped, result.stopped
    s = result.stats  # what CI's one-line summary keeps: the counts, then each note but the long ones on every run
    why = f"{s.functions} function(s), {s.inputs} inputs, {s.dropped} dropped: " + " | ".join(
        n for n in result.notes if not n.startswith(("hid ", "ran your code in a sandbox")))
    assert result.verdict == "proven" and "changed" in [f.kind for f in result.findings], why
    assert any(note.startswith("ran your code in a sandbox") for note in result.notes), result.notes


def test_a_check_under_isolate_stops_and_says_why_where_there_is_no_sandbox(make_repo, monkeypatch):
    def missing():
        raise isolate.Unavailable("no sandbox here: install one")

    monkeypatch.setattr(isolate, "mechanism", missing)
    repo = make_repo({"shop.py": "def price(a):\n    return a\n"}, {"shop.py": "def price(a):\n    return a + 1\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=5, mutants=False, isolate=True))
    assert result.stopped == "no sandbox here: install one" and not result.findings


def test_the_sandbox_each_system_has_and_what_to_do_without_one(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(isolate.Unavailable, match="container, or in a CI job"):
        isolate.mechanism()
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(isolate.shutil, "which", lambda name, path=None: None)
    with pytest.raises(isolate.Unavailable, match="apt install bubblewrap"):
        isolate.mechanism()
    monkeypatch.setattr(isolate.shutil, "which", lambda name, path=None: "/usr/bin/bwrap")
    assert isolate.mechanism() == "bubblewrap"
    monkeypatch.setattr(sys, "platform", "win32")
    assert isolate.mechanism() == "AppContainer"


def test_a_sandbox_that_cannot_start_says_what_it_needs():
    said = isolate.trouble("bwrap: setting up uid map: Permission denied\n")
    assert "bubblewrap could not start" in said and "user namespaces" in said and "AppArmor" in said
    assert "uid map" in said
    assert isolate.trouble("") == "llmproof could not start your code in its sandbox: no output"


def test_bubblewrap_shares_only_the_system_the_folders_it_reads_and_the_workspace():
    args = isolate.bwrap_args("bwrap", "/tmp/llmproof-x", ["/home/u/project"], "/home/u/project", ["python", "t.py"])
    assert args[:4] == ["bwrap", "--unshare-all", "--die-with-parent", "--new-session"]
    assert args[-5:] == ["--chdir", "/home/u/project", "--", "python", "t.py"], args
    triples = [args[i:i + 3] for i in range(len(args) - 2)]
    assert ["--ro-bind", "/home/u/project", "/home/u/project"] in triples
    assert args.count("--bind") == 1 and ["--bind", "/tmp/llmproof-x", "/tmp/llmproof-x"] in triples  # writable
    assert args.index("--bind") > max(i for i, a in enumerate(args) if a == "--ro-bind")  # last, over the rest
    for hidden in ("/", "/home", "/home/u", "/run", "/var", "/mnt", "/root"):
        assert ["--ro-bind", hidden, hidden] not in triples, hidden
    assert ["--tmpfs", "/tmp"] in [args[i:i + 2] for i in range(len(args) - 1)]


def test_a_virtual_environment_is_read_with_its_base_python(tmp_path):
    base = tmp_path / "base"
    venv = tmp_path / "venv"
    if os.name == "nt":
        (base).mkdir()
        exe = venv / "Scripts" / "python.exe"
        home = base
    else:
        (base / "bin").mkdir(parents=True)
        exe = venv / "bin" / "python"
        home = base / "bin"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    (venv / "pyvenv.cfg").write_text(f"home = {home}\ninclude-system-site-packages = false\n", encoding="utf-8")
    found = {os.path.realpath(p) for p in isolate.roots(str(exe))}
    assert found == {os.path.realpath(venv), os.path.realpath(base)}, found
    assert isolate.roots("no-such-program-anywhere", search=str(tmp_path)) == []


def test_the_program_goes_by_its_real_folder_where_the_box_holds_it(tmp_path):
    # v0.2.0rc1's release run: the source archive's tests ran Python as .../llmproof-0.2.0rc1/../../sdist-venv/bin/
    # python, and bubblewrap, whose box holds each folder where it really is, found nothing by that name.
    name = "python.exe" if os.name == "nt" else "python"
    real = tmp_path / "venv" / ("Scripts" if os.name == "nt" else "bin")
    real.mkdir(parents=True)
    (real / name).write_bytes(b"")
    (real / name).chmod(0o755)  # shutil.which finds only what can be run
    (tmp_path / "sdist" / "llmproof-0.2.0").mkdir(parents=True)
    want = os.path.join(os.path.realpath(real), name)
    assert isolate.in_box(str(tmp_path / "sdist" / "llmproof-0.2.0" / ".." / ".." / "venv" / real.name / name)) == want
    assert isolate.in_box(name, search=str(real)) == want  # found on PATH, where bubblewrap would have looked
    assert isolate.in_box(os.path.join("..", "venv", real.name, name), cwd=tmp_path / "sdist") == want  # from cwd
    assert isolate.in_box("no-such-program-anywhere", search=str(real)) == "no-such-program-anywhere"
    try:
        os.symlink(tmp_path / "venv", tmp_path / "linked", target_is_directory=True)
        (real / "base-python").symlink_to(real / name)
    except OSError:  # Windows, without Developer Mode or the right to make links
        pytest.skip("this account can't make symbolic links")
    assert isolate.in_box(str(tmp_path / "linked" / real.name / name)) == want  # through a linked folder
    # The file itself stays as it is named: a virtual environment's python, a link to the base Python, run by the
    # base's own name would leave the environment.
    assert isolate.in_box(str(real / "base-python")) == os.path.join(os.path.realpath(real), "base-python")


def test_bubblewraps_command_names_the_program_where_the_box_holds_it(tmp_path):
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python").write_bytes(b"")
    (tmp_path / "sdist" / "pkg").mkdir(parents=True)
    (tmp_path / "ws").mkdir()
    box = object.__new__(isolate.Box)  # no sandbox is made: only its command line is looked at
    box.workspace, box.project, box._bwrap = os.path.realpath(tmp_path / "ws"), None, "bwrap"
    given = str(tmp_path / "sdist" / "pkg" / ".." / ".." / "venv" / "bin" / "python")
    args = box.command([given, "t.py"], tmp_path / "ws", {"PATH": ""})
    real = os.path.realpath(venv)
    assert args[-3:] == ["--", os.path.join(real, "bin", "python"), "t.py"], args
    assert ["--ro-bind", real, real] in [args[i:i + 3] for i in range(len(args) - 2)], args


def test_generic_rights_count_as_the_file_rights_they_stand_for():
    assert isolate._specific(0x80000000 | 0x20000000) == isolate._READ  # GENERIC_READ | GENERIC_EXECUTE
    assert isolate._specific(0x10000000) == isolate._FULL
    assert isolate._specific(0x1200A9) == 0x1200A9


def test_a_workspace_whose_sandbox_cannot_be_made_stops_and_leaves_nothing_behind(monkeypatch):
    def missing():
        raise isolate.Unavailable("no sandbox here")

    monkeypatch.setattr(isolate, "mechanism", missing)
    before = set(os.listdir(tempfile.gettempdir()))
    with pytest.raises(isolate.Unavailable, match="no sandbox here"):
        sandbox.Workspace(isolate_runs=True)
    assert set(os.listdir(tempfile.gettempdir())) == before


def test_a_run_meant_for_a_sandbox_never_runs_without_it():
    assert sandbox._box({}) is None
    assert sandbox._box({"LLMPROOF_BOX": f"{os.getpid() + 1}-abc"}) is None  # the box of the llmproof around this one
    with pytest.raises(RuntimeError, match="sandbox that no longer exists"):
        sandbox._box({"LLMPROOF_BOX": f"{os.getpid()}-gone"})


def test_isolate_is_an_option_of_check_and_review():
    for command in ("check", "review"):
        assert cli._options(cli._parser().parse_args([command, "--isolate"])).isolate is True
        assert cli._options(cli._parser().parse_args([command])).isolate is False


def test_an_agent_can_ask_for_the_sandbox_but_never_turn_off_the_one_its_server_was_started_with(tmp_path,
                                                                                                monkeypatch):
    from llmproof import engine, mcp

    asked: list = []
    monkeypatch.setattr(mcp, "check", lambda options, say=None: (asked.append(options.isolate), engine.Result())[1])
    for started, arguments in ((False, {}), (False, {"isolate": True}), (True, {}), (True, {"isolate": False})):
        server = mcp.Server(tmp_path, say=lambda message: None, isolate=started)
        reply = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": "llmproof_check", "arguments": arguments}})
        assert "result" in reply, reply
    assert asked == [False, True, True, True]
    wrong = mcp.Server(tmp_path, say=lambda message: None).handle(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "llmproof_check", "arguments": {"isolate": "yes"}}})
    assert "isolate must be a bool" in wrong["error"]["message"]
    assert cli._parser().parse_args(["mcp", "--isolate"]).isolate is True


def test_the_hook_runs_its_background_check_in_the_sandbox_too():
    from llmproof import hook

    assert cli._parser().parse_args(["hook", "--isolate"]).isolate is True
    assert hook._options({"isolate": True}).isolate is True
    assert hook._options({"isolate": "yes"}).isolate is False  # only with its type


@pytest.mark.skipif(sys.platform != "win32", reason="AppContainers are Windows's")
def test_clean_takes_back_every_folder_the_sandbox_was_let_read(tmp_path, monkeypatch):
    monkeypatch.setattr(isolate, "NAME", "llmproof.isolate.tests")  # a profile of the test's, not the real one
    monkeypatch.setattr(isolate, "_sid", None)
    monkeypatch.setattr(isolate, "_ledger", lambda: tmp_path / "grants.txt")
    folder = tmp_path / "granted"
    folder.mkdir()
    (folder / "inside.txt").write_text("x", encoding="utf-8")
    sid = isolate._profile()
    isolate._grant(str(folder), sid, isolate._READ)
    assert isolate._can(str(folder), [sid], isolate._READ)
    assert (tmp_path / "grants.txt").read_text(encoding="utf-8").splitlines() == [str(folder)]
    isolate._grant(str(folder), sid, isolate._READ)  # granted already: nothing added, nothing listed twice
    assert (tmp_path / "grants.txt").read_text(encoding="utf-8").splitlines() == [str(folder)]
    assert isolate.forget() == [str(folder)]
    assert not isolate._can(str(folder), [sid], isolate._READ)
    assert not (tmp_path / "grants.txt").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="AppContainers are Windows's")
def test_a_sandbox_whose_profile_was_removed_meanwhile_makes_it_again(tmp_path, monkeypatch):
    # `llmproof clean` in another process removes the profile while a long-lived one (llmproof mcp --isolate) runs on.
    monkeypatch.setattr(isolate, "NAME", "llmproof.isolate.tests")  # a profile of the test's, not the real one
    monkeypatch.setattr(isolate, "_sid", None)
    monkeypatch.setattr(isolate, "_ledger", lambda: tmp_path / "grants.txt")
    ws = sandbox.Workspace(isolate_runs=True, project=tmp_path)
    try:
        assert sandbox.run([sys.executable, "--version"], tmp_path, ws.env(), 120).code == 0
        isolate._windows().env.DeleteAppContainerProfile(isolate.NAME)  # as `llmproof clean` does
        run = sandbox.run([sys.executable, "--version"], tmp_path, ws.env(), 120)
        assert run.code == 0 and run.output.startswith("Python"), run.output
    finally:
        ws.cleanup()
        isolate.forget()
    assert isolate._sid is None  # forgotten in this process too: the next run makes the profile again


def test_without_a_sandbox_a_run_is_where_it_always_was(tmp_path):
    # A workspace without --isolate has no box, and its runs start as before.
    ws = sandbox.Workspace()
    try:
        assert ws.box is None and "LLMPROOF_BOX" not in ws.env()
        run = sandbox.run([sys.executable, "--version"], Path(tmp_path), ws.env(), 60)
        assert run.code == 0
    finally:
        ws.cleanup()
