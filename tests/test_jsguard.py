"""What the JavaScript llmproof calls may do to your machine (_jsguard.mjs): it finds what it would find in your project's folder, a
call at a time, and no file of yours changes, no program starts, and nothing that runs there already is reached."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from llmproof import jsengine, report, sandbox
from llmproof.engine import Options, check

HERE = Path(__file__).parent / "files"
NODE, WHY = jsengine.find_node(None)
pytestmark = pytest.mark.skipif(NODE is None, reason=f"needs Node 22.18 or later: {WHY}")


@pytest.fixture
def workspace():
    ws = sandbox.Workspace()
    for name in ("run.mjs", "fakes.mjs"):
        shutil.copyfile(HERE / name, ws.bin / name)
    yield ws
    ws.cleanup()


@pytest.fixture
def listening():
    """A server of yours that runs on this machine: its port, and the first bytes of whatever reached it."""
    heard: list[bytes] = []
    server = socket.create_server(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                connection, _ = server.accept()
            except OSError:
                return
            with connection:
                heard.append(connection.recv(60))
                connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")

    threading.Thread(target=serve, daemon=True).start()
    yield server.getsockname()[1], heard
    server.close()


def _put(folder: Path, files: dict) -> Path:
    for rel, held in files.items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if rel.endswith("/"):
            path.mkdir(exist_ok=True)
        else:
            path.write_bytes(held if isinstance(held, bytes) else held.encode("utf-8"))
    return folder


def _held(folder: Path) -> dict:
    """Everything in a folder: what each file holds, and when it was last changed."""
    return {str(path.relative_to(folder)): (path.stat().st_mtime_ns, path.read_bytes()) if path.is_file() else None
            for path in sorted(folder.rglob("*"))}


def _database(path: Path, *texts: str, wal: bool = False) -> None:
    """A database of todos. wal: with what was written last still in its log, as while an app of yours has it open."""
    path.parent.mkdir(parents=True, exist_ok=True)
    made = path.with_name(f"making {path.name}")
    with contextlib.closing(sqlite3.connect(made)) as con:
        con.execute("create table todos (id integer primary key, text text)")
        if wal:
            con.execute("pragma journal_mode = wal")
        con.executemany("insert into todos (text) values (?)", [(text,) for text in texts])
        con.commit()
        for end in ("", "-wal") if wal else ("",):
            shutil.copyfile(f"{made}{end}", f"{path}{end}")
    for end in ("", "-wal", "-shm"):
        Path(f"{made}{end}").unlink(missing_ok=True)


def _link(folder: Path, link: Path) -> None:
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(folder), str(link))
    else:
        os.symlink(folder, link)


def _unlink(link: Path) -> None:
    os.rmdir(link) if sys.platform == "win32" else os.unlink(link)


def _ran(ws: sandbox.Workspace, how: str, work: Path, project: Path, operations: str, checkout: Path | None = None, **job) -> dict:
    """How each operation ended: {name: {"value"} or {"threw", ...}}, and under the guard the programs it was "told" to start, what it
    "lacks", and the code it ended the process with ("exit")."""
    held = {"project": str(project), "checkout": str(checkout or project), "work": str(work), "operations": operations, **job}
    allowed = jsengine.permission(NODE, ws.dir) if how == "guarded" else []
    run = sandbox.run([str(NODE), *allowed, str(ws.bin / "run.mjs"), how, str(ws.file("job", held))], ws.scratch(),
                      ws.env({"NODE_NO_WARNINGS": "1"}), 300)
    assert run.code == 0, run.output[-3000:]
    return json.loads((work / "ended.json").read_text(encoding="utf-8"))


def _both(ws: sandbox.Workspace, tmp_path: Path, project: Path, operations: str, checkout: Path | None = None, alive: dict | None = None,
          **job) -> tuple[dict, dict]:
    """{name: (how it ended for real, how it ended as llmproof runs it)} for each operation that didn't end the same, and what each
    came to under the guard (_ran). alive: the ports it is given there, where something listens."""
    work = tmp_path / "real"
    work.mkdir()
    with ThreadPoolExecutor(2) as pool:
        real = pool.submit(_ran, ws, "real", work, project, operations, checkout, **job)
        guarded = pool.submit(_ran, ws, "guarded", ws.dir, project, operations, **{**job, **({"ports": alive} if alive else {})})
        wanted, found = real.result(), guarded.result()
    assert len(wanted) > 15 and set(wanted) == set(found)
    said = {name: {key: ended[key] for key in ended if key not in ("told", "lacks", "exit")} for name, ended in found.items()}
    return {name: (wanted[name], said[name]) for name in wanted if wanted[name] != said[name]}, found


# ---------------------------------------------------------------- what code does with files, for real and as llmproof runs it

def test_code_finds_and_changes_files_as_it_would_in_your_project_and_yours_stay_as_they_are(tmp_path, workspace):
    project = _put(tmp_path / "project", {
        "data.json": '{"n": 1}', "settings.ini": "[a]\nb = 1\n", "sub/a.txt": "first\nsecond\n", "sub/deep/b.txt": "deep",
        "other/o.txt": "o", "locked.txt": "locked", "empty/": "", "operations.mjs": (HERE / "operations.mjs").read_bytes()})
    os.utime(project / "data.json", (1_700_000_000, 1_700_000_000))  # a whole second, which every copy keeps to the last digit
    os.chmod(project / "locked.txt", stat.S_IREAD)
    _link(project / "sub", project / "linked")
    before = _held(project)
    try:
        assert _both(workspace, tmp_path, project, "operations.mjs", links={"linked": "sub"})[0] == {}
        assert _held(project) == before
    finally:
        _unlink(project / "linked")
        os.chmod(project / "locked.txt", stat.S_IREAD | stat.S_IWRITE)


def test_a_database_your_code_opens_is_a_copy_and_yours_stays_as_it_is(tmp_path, workspace):
    project = _put(tmp_path / "project", {"databases.mjs": (HERE / "databases.mjs").read_bytes(), "notes.txt": "no database\n" * 20})
    for name in ("app", "sub/other", "it's"):
        _database(project / f"{name}.db", f"{name} one", f"{name} two")
    _database(project / "wal.db", "wal one", "wal two", wal=True)
    before = _held(project)
    differ, found = _both(workspace, tmp_path, project, "databases.mjs")
    assert differ == {} and _held(project) == before
    assert {name for name, ended in found.items() if ended["lacks"]} == set()


def test_files_that_a_packages_native_code_opens_are_copies_too(tmp_path, workspace):
    native = ("better-sqlite3/build/Release/better_sqlite3", "sqlite3/build/Release/node_sqlite3", "@libsql/any/libsql", "bcrypt/lib/bcrypt",
              "classic-level/prebuilds/any/classic-level", "@img/sharp-any/lib/sharp-any")
    project = _put(tmp_path / "project", {
        "native.mjs": (HERE / "native.mjs").read_bytes(), "one.png": "one", "sub/two.png": "two", "store/a.ldb": "old a", "store/b.ldb": "old b",
        **{f"node_modules/{name}.node": "" for name in native}})
    for name in ("app", "sub/other"):
        _database(project / f"{name}.db", f"{name} one", f"{name} two")
    before = _held(project)
    differ, found = _both(workspace, tmp_path, project, "native.mjs", fakes=True)
    assert differ == {} and _held(project) == before
    assert {name for name, ended in found.items() if ended["lacks"]} == set()


def test_the_old_version_finds_every_file_and_module_where_the_old_commit_had_it(tmp_path, workspace):
    head = "import { readFileSync } from 'node:fs';\nimport path from 'node:path';\n"
    where = ("\n\n\nexport function where() {\n  return [import.meta.filename, import.meta.url];\n}\n\n"
             "export function breaks() {\n  throw new Error('x');\n}\n\nexport const beside = () => ['res.txt', 'gone.txt']"
             ".map((name) => readFileSync(path.join(import.meta.dirname, name), 'utf8'));\n")
    cjs = "exports.b = require('./b').b;\nexports.file = __filename;\nexports.folder = __dirname;\n"
    same = "import { VERSION as fromChanged } from './a.mjs';\nexport const VERSION = 0;\nexport { fromChanged };\n"
    old = {"package.json": '{"name": "app", "imports": {"#version": "./pkg/a.mjs"}, "exports": {"./gone": "./pkg/gone.mjs"}}',
           "pkg/a.mjs": f"{head}export const VERSION = 1;{where}", "pkg/same.mjs": same,
           "pkg/gone.mjs": "export const WHAT = 'gone';\nexport const where = import.meta.filename;\n",
           "util.mjs": "export const WHAT = 'module';\n", "conf/index.mjs": "export const WHAT = 'folder';\n",
           "old_folder/deep/m.mjs": "export const WHAT = 'deep';\n", "cjs/a.js": f"exports.VERSION = 1;\n{cjs}",
           "cjs/b.js": "exports.b = 1;\n", "cjs/gone.js": "exports.WHAT = 'gone';\n", "cjs/lib/index.js": "exports.WHAT = 'lib';\n",
           "cjs/same.cjs": "exports.b = 0;\n", "pkg/res.txt": "old resource", "pkg/gone.txt": "gone resource",
           "data/changed.json": '["old"]', "data/gone.json": '["gone"]', "data/same.json": "same", "old_folder/deep/z.txt": "z",
           "templates/t.txt": "t"}
    new = {"package.json": '{"name": "app", "imports": {"#version": "./pkg/same.mjs"}, "exports": {"./gone": "./pkg/same.mjs"}}',
           "pkg/a.mjs": f"{head}\n// moved\nexport const VERSION = 2;\nexport const onlyNew = 3;{where}", "pkg/same.mjs": same,
           "pkg/fresh.mjs": "", "util/index.mjs": "export const WHAT = 'folder';\n", "conf.mjs": "export const WHAT = 'module';\n",
           "new_folder/in/n.mjs": "", "new_folder/in/n.txt": "n", "cjs/a.js": f"exports.VERSION = 2;\nexports.more = 1;\n{cjs}",
           "cjs/b.js": "exports.b = 2;\n", "cjs/fresh.js": "exports.WHAT = 'fresh';\n", "cjs/same.cjs": "exports.b = 0;\n",
           "pkg/res.txt": "new resource", "pkg/added.txt": "added resource", "data/changed.json": '["new one"]',
           "data/added.json": "added", "data/same.json": "same", "templates/t.txt": "t", "templates/new/only.txt": "only"}
    kept = {"old_operations.mjs": (HERE / "old_operations.mjs").read_bytes()}
    ignored = {"notes/today.txt": "today", "local.txt": "local", "dist/built.mjs": "export const BUILT = 'now';\n",
               "node_modules/dep/index.js": "module.exports = 'dep';\n", "node_modules/dep/package.json": '{"name": "dep"}'}
    project = _put(tmp_path / "project", {**new, **ignored, **kept})
    checkout = _put(tmp_path / "checkout", {**old, **ignored, **kept})
    _put(workspace.base, {**old, **kept})
    workspace.link_packages(project, workspace.base)
    before = _held(project), _held(workspace.base)
    touched = sorted(rel for rel in {*old, *new} if old.get(rel) != new.get(rel))
    assert _both(workspace, tmp_path, project, "old_operations.mjs", checkout,
                 guard={"old": {"base": str(workspace.base), "touched": touched}})[0] == {}
    assert (_held(project), _held(workspace.base)) == before


# ---------------------------------------------------------------- programs, and what runs on this machine already

def test_each_way_to_start_a_program_ends_as_it_would_and_none_starts(tmp_path, workspace):
    mark = "import { writeFileSync } from 'node:fs';\nwriteFileSync(new URL('started', import.meta.url), '');\n"
    project = _put(tmp_path / "project", {
        "programs.mjs": (HERE / "programs.mjs").read_bytes(), "quiet.mjs": mark + "process.exitCode = 0;\n",
        "fails.mjs": mark + "process.stderr.write('error: made to fail by llmproof\\n');\nprocess.exitCode = 1;\n"})
    differ, found = _both(workspace, tmp_path, project, "programs.mjs")
    assert differ == {} and not (project / "started").exists()
    assert found["quietSpawn"]["told"] == found["quietExec"]["told"] == found["quietExecFileSync"]["told"] == ["node quiet.mjs"]
    assert found["quietSpawnGiven"]["told"] == ["node quiet.mjs <<< onetwo"]  # what it is given to read is part of what it is asked
    assert found["quietForkOptions"]["told"] == ["node quiet.mjs a"] and found["missingSpawn"]["told"] == []
    assert found["quietSpawn"]["lacks"] == [["answer", "node"]]
    assert {name for name, ended in found.items() if not ended["told"]} == {
        name for name in found if name.startswith(("missing", "quietWrong"))} - {"missingExec", "missingExecSync"}  # a shell says so


def test_what_runs_on_this_machine_hears_nothing_and_a_server_of_the_codes_own_answers(tmp_path, workspace, listening):
    port, heard = listening
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as messages:
        messages.bind(("127.0.0.1", 0))
        with socket.create_server(("127.0.0.1", 0)) as free, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as quiet:
            quiet.bind(("127.0.0.1", 0))
            nobody = {"REACH_PORT": str(free.getsockname()[1]), "REACH_MESSAGES": str(quiet.getsockname()[1])}
        alive = {"REACH_PORT": str(port), "REACH_MESSAGES": str(messages.getsockname()[1])}
        project = _put(tmp_path / "project", {"reach.mjs": (HERE / "reach.mjs").read_bytes()})
        before = _held(project)
        differ, found = _both(workspace, tmp_path, project, "reach.mjs", ports=nobody, alive=alive)
        assert differ == {} and heard == []  # for real nothing listened there, and here something did
        assert _held(project) == before
        messages.setblocking(False)
        with pytest.raises(BlockingIOError):
            messages.recv(100)
    assert found["fetch"]["lacks"] == found["connect"]["lacks"] == [["service", f"localhost:{port}"]]
    assert found["message"]["lacks"] == [["message", f"localhost:{alive['REACH_MESSAGES']}"]]
    assert {name for name in found if name.startswith("own") and found[name]["lacks"]} == {"ownServerOnHost"}  # which asks another's too


def test_what_code_meets_at_the_limits_llmproof_sets_it(tmp_path, workspace):
    project = _put(tmp_path / "project", {
        "limits.mjs": (HERE / "limits.mjs").read_bytes(), ".env": "KEY=sk-live", "config/credentials.json": "{}", "config/a.json": "{}",
        "certs/test.pem": "a test's own", "large.bin": b"\0" * (21 * 1024 * 1024), "node_modules/keytar/build/Release/keytar.node": "",
        "node_modules/better-sqlite3/build/better_sqlite3.node": "", "node_modules/node-pty/build/Release/pty.node": "",
        "node_modules/@prisma/engines/query_engine-any.dll.node": ""})
    with contextlib.closing(sqlite3.connect(project / "large.db")) as con:
        con.execute("create table t as select zeroblob(21 * 1024 * 1024) as a")
    before = _held(project)
    other = subprocess.Popen([sys.executable, "-I", "-m", "http.server", "0", "--bind", "127.0.0.1"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    try:
        found = _ran(workspace, "guarded", workspace.dir, project, "limits.mjs", guard={"shared": ["certs/test.pem"]},
                     env={"OTHER_PROCESS": str(other.pid), "HOME_OF_TEST": "home", "FAKES_REACH": str(tmp_path)}, fakes=True)
        assert other.poll() is None  # no signal reached it
    finally:
        other.kill()
        other.wait()
    assert _held(project) == before

    def ended(name: str) -> tuple:
        return found[name].get("value", found[name].get("threw")), found[name]["told"], found[name]["lacks"], found[name].get("exit")

    env, credentials = ["kept file", ".env"], ["kept file", "config/credentials.json"]
    for name, lost in (("secret", env), ("secretPromised", credentials)):
        value, _, lacks, _ = ended(name)
        assert value[:2] == ["Error", "ENOENT"] and lacks == [lost] and "llmproof" not in value[2]
    assert ended("secretIsThere") == ([False, False, ["a.json"]], [], [env], None)
    assert ended("secretGitKeeps") == ("a test's own", [], [], None) and ended("secretOfTheCallItself")[0] == "A=1"
    assert ended("largeRead") == (21 * 1024 * 1024, [], [], None) and ended("largeAnew") == ("x", [], [], None)
    for name, lost in (("largeAppended", "large.bin"), ("largeFolder", ".")):
        value, _, lacks, _ = ended(name)
        assert value[:2] == ["Error", "EACCES"] and lacks == [["large file", lost]], (name, value, lacks)
    assert ended("link")[0][:2] == ["Error", "EPERM"] and ended("link")[2] == [["link", "linked"]]
    assert ended("largeDatabase") == ([1, "attempt to write a readonly database"], [], [["large file", "large.db"]], None)
    assert ended("largeDatabaseNative")[2] == [["large file", "large.db"]]
    assert ended("attachedByParameter")[2] == [["attached", "attach ? as o"]]
    for name, what in (("engine", "the database that Prisma's engine opens"), ("terminal", "a terminal"), ("password", "your password store")):
        assert ended(name)[0] == "Error" and ended(name)[2] == [["device", what]] and what in found[name]["says"]
    assert not (tmp_path / "reached").exists()

    assert ended("exits")[1:] == (["git push"], [["answer", "git"]], 3)
    assert ended("exitsAndGoesOn")[1:] == ([], [], 3)  # nothing it does after that counts
    assert [ended(name)[3] for name in ("exitsWithItsCode", "exitsWithText", "exitsAtOnce", "exitsLater", "aborts")] == [5, 6, 7, 8, "abort"]
    assert ended("becomes")[3] == 0 and ended("becomes")[1] in (["/bin/ls -l 'a b'"], [])  # Node has it on some systems alone

    assert ended("changes")[0].endswith("config") and ended("andTheNextCall")[0] == [None, "home", "<root>", None]
    assert ended("signal")[:2] == (True, [f"kill -TERM {other.pid}"]) and ended("signalNamed")[:2] == (True, [f"kill -KILL {other.pid}"])
    assert ended("signalAsks") == (True, [], [], None)
    assert ended("asksInAFolder")[:2] == (0, ["cd config && npm run 'build it' <<< yes"])
    assert ended("asksAProgramByItsPath")[:2] == ("", ["node config/a.mjs ."])  # alike on every machine

    for name, host in (("name", "api.example.com"), ("nameCalled", "example.com"), ("nameResolver", "example.org"),
                       ("nameLookup", "db.example.com"), ("request", "api.example.com"), ("fetched", "api.example.com")):
        value, _, lacks, _ = ended(name)
        assert "ECONNREFUSED" in value and lacks == [["machine", host]], (name, value, lacks)
    # A browser asks the site its page came from, where Node calls it no address
    assert ended("fetchedHere") == (["fetch failed", "ECONNREFUSED"], [], [["service", "/api/items?page=2"]], None)
    assert ended("fetchedHereAsRequest")[0] == ["http://localhost:3000/api/items", "POST", True, "x", "fetch failed", "ECONNREFUSED"]
    assert ended("fetchedHereAsRequest")[2] == [["service", "localhost:3000"]]
    assert ended("fetchedNowhere")[0] == ["TypeError", "Failed to parse URL from http://"] and ended("fetchedNowhere")[2] == []


# ---------------------------------------------------------------- a whole check, from your change to its proof

def _check(repo, **extra):
    return check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False, **extra))


def _proven(result) -> dict:
    return {f.function: (f.call, f.expected, f.actual) for f in result.findings}


TODOS = """\
import { appendFileSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";

const FILE = path.join(import.meta.dirname, "..", "data", "todos.json");

export function add(title: string, urgent: boolean): number {
  const all = JSON.parse(readFileSync(FILE, "utf8"));
  all.push({ title, urgent });
  writeFileSync(FILE, JSON.stringify(all));
  return all.length;
}

export function log(line: string): string {
  appendFileSync("data/log.txt", line); // Node's own code for this opens the file by its name again
  return `logged ${readFileSync("data/log.txt", "utf8")}`;
}

export function clear(folder: string): string {
  rmSync("data", { recursive: true, force: true });
  return `cleared ${folder}`;
}
"""


@pytest.mark.parametrize("temp", ["plain", "linked"])
def test_a_check_changes_none_of_your_files_and_each_call_finds_them_as_they_are(make_repo, request, temp):
    # Found on 23 December: llmproof calls your functions on inputs it makes up, and each of those calls really wrote. One check
    # left hundreds of rows in a test app's own todos.json, for both versions and for each run of a proof.
    if temp == "linked":  # as on macOS, where each copy was taken for a file of yours, by another name, and copied again
        request.getfixturevalue("linked_temp")
    data = {"data/todos.json": '[{"title": "milk"}, {"title": "eggs"}]', "data/deep/kept.txt": "kept"}
    changed = TODOS.replace("all.length;", "all.length + 1;").replace("cleared ", "emptied ").replace("logged ", "noted ")
    repo = make_repo({"src/todos.ts": TODOS, **data}, {"src/todos.ts": changed})
    before = _held(repo / "data")
    result = _check(repo)
    assert _held(repo / "data") == before
    found = _proven(result)
    assert set(found) == {"src/todos.ts:add", "src/todos.ts:log", "src/todos.ts:clear"}, (result.notes, result.stopped)
    assert found["src/todos.ts:add"][1:] == ("returned 3", "returned 4")  # two were there, whatever the calls before it wrote
    assert found["src/todos.ts:log"][1:] == ('returned "logged "', 'returned "noted "')
    again = subprocess.run([NODE, "--import", f"./.llmproof/findings/{jsengine.HOOK_FILE}", "--test",
                            *[f.test_file for f in result.findings]], cwd=repo, capture_output=True, text=True, timeout=120)
    assert again.returncode == 1 and "fail 3" in again.stdout, again.stdout[-2000:]  # and a proof you run yourself
    assert _held(repo / "data") == before


def test_a_check_starts_none_of_the_programs_your_code_asks_for(make_repo):
    # A changed `deploy(version)` really deployed whatever version llmproof made up.
    source = ("import {{ {function} }} from 'node:child_process';\n\nexport function ship(version: string): string {{\n"
              "  {function}(process.execPath, ['mark.mjs', version]);\n  return `{said} ${{version}}`;\n}}\n")
    mark = "import { writeFileSync } from 'node:fs';\nwriteFileSync(`shipped-${Date.now()}`, process.argv[2]);\n"
    names = ("spawnSync", "execFileSync", "spawn", "execFile")
    repo = make_repo({"mark.mjs": mark, **{f"src/{name}.ts": source.format(function=name, said="shipped") for name in names}},
                     {f"src/{name}.ts": source.format(function=name, said="sent") for name in names})
    result = _check(repo)
    time.sleep(0.5)  # one that was started would have made its file by now
    assert [path.name for path in repo.iterdir() if path.name.startswith("shipped-")] == []
    assert not result.stopped and not result.findings
    for name in names:
        assert any(f"src/{name}.ts:ship" in note and "the program node" in note for note in result.notes), (name, result.notes)


def test_a_check_keeps_your_real_secrets_from_your_code_and_from_its_report(make_repo):
    source = ("import {{ readFileSync }} from 'node:fs';\n\nexport function setting(name: string): string {{\n"
              "  const text = readFileSync('.env', 'utf8');\n  return `${{name}}{mark} ${{text}}`;\n}}\n")
    repo = make_repo({"src/env.ts": source.format(mark=":"), ".gitignore": ".env\n"}, {"src/env.ts": source.format(mark=" =")})
    (repo / ".env").write_text("API_KEY=nobody may see this one\n", encoding="utf-8")  # in no known key's shape, which reports leave out anyway
    result = _check(repo)
    assert "nobody may see" not in json.dumps(report.to_json(result)) and not result.findings
    written = [path for path in (repo / ".llmproof").rglob("*") if path.is_file()]
    assert not any(b"nobody may see" in path.read_bytes() for path in written)
    assert any("src/env.ts:setting" in note and "the file .env" in note for note in result.notes), result.notes


def test_a_check_reaches_nothing_that_runs_on_your_machine_already(make_repo, listening):
    # A dev server, a database or a queue on localhost took the calls llmproof made up as real ones.
    port, heard = listening
    source = ("import net from 'node:net';\n\nexport async function reset(user: string): Promise<string> {{\n"
              "  await fetch('http://localhost:{port}/users/' + user, {{ method: 'DELETE' }});\n  return `{said} ${{user}}`;\n}}\n\n"
              "export function push(job: string): Promise<string> {{\n  return new Promise((resolve, reject) => {{\n"
              "    const socket = net.connect({port}, () => {{\n      socket.end(job);\n      resolve(`{said} ${{job}}`);\n    }});\n"
              "    socket.on('error', reject);\n  }});\n}}\n")
    repo = make_repo({"src/api.ts": source.format(port=port, said="reset")}, {"src/api.ts": source.format(port=port, said="done")})
    result = _check(repo)
    assert heard == [] and not result.stopped
    assert not result.findings, _proven(result)
    for name in ("reset", "push"):
        assert any(f"src/api.ts:{name}" in note and f"localhost:{port}" in note for note in result.notes), result.notes


def test_code_that_asks_its_own_site_by_a_path_alone_is_told_so_and_not_counted_as_checked(make_repo):
    # 24 December: fetch('/api/items') is no address to Node, so each call ended there, and the functions counted as checked.
    source = "export interface Item { id: number }\n\nexport function label(name: string): string {\n  return name.trim();\n}\n"
    asks = ("\nexport async function items(): Promise<Item[]> {\n  const answer = await fetch('/api/items');\n  return answer.json();\n}\n\n"
            "export async function save(name: string): Promise<boolean> {\n"
            "  const answer = await fetch('/api/items', { method: 'POST', body: JSON.stringify({ name }) });\n  return answer.ok;\n}\n")
    result = _check(make_repo({"src/items.ts": source}, {"src/items.ts": source + asks}))
    assert not result.stopped and not result.findings and result.stats.functions == 0, result.notes
    for name in ("items", "save"):
        assert any(f"skipped src/items.ts:{name}" in note and "the service at /api/items" in note for note in result.notes), result.notes


def test_code_that_tells_where_it_is_or_quotes_a_file_error_is_no_false_alarm(make_repo):
    # The old version ran from a copy in a temporary folder, and each path it gave was "changed".
    module = ("import path from 'node:path';\nimport { readFileSync } from 'node:fs';\n\n"
              "export function where(name: string): string {\n  const here = path.join(import.meta.dirname, name);\n  return here;\n}\n\n"
              "export function run(name: string): string {\n  const from = process.cwd();\n  return `${from} ${import.meta.url} ${name}`;\n}\n\n"
              "export function load(name: string): string {\n  try {\n    const text = readFileSync(path.join(import.meta.dirname, name), 'utf8');\n"
              "    return text;\n  } catch (error) {\n    return String(error);\n  }\n}\n")
    common = ("const path = require('path');\n\nfunction beside(name) {\n  const here = path.resolve(__dirname, name);\n"
              "  return [here, __filename];\n}\nmodule.exports = { beside };\n")
    new = module.replace("  const here = path.join(import.meta.dirname, name);\n  return here;\n", "  return path.join(import.meta.dirname, name);\n") \
        .replace("  const from = process.cwd();\n  return `${from} ", "  return `${process.cwd()} ") \
        .replace("    const text = readFileSync(path.join(import.meta.dirname, name), 'utf8');\n    return text;\n",
                 "    return readFileSync(path.join(import.meta.dirname, name), 'utf8');\n")
    repo = make_repo({"src/where.ts": module, "src/beside.cjs": common}, {
        "src/where.ts": new, "src/beside.cjs": common.replace("  const here = path.resolve(__dirname, name);\n  return [here, __filename];\n",
                                                              "  return [path.resolve(__dirname, name), __filename];\n")})
    result = _check(repo)
    assert result.verdict == "held" and result.stats.functions == 4, (_proven(result), result.notes, result.stopped)


def test_code_finds_your_projects_files_from_the_folder_you_run_it_in_and_the_old_version_the_old_ones(make_repo):
    # It ran in an empty folder, so whatever read './config/rates.json' failed alike in both versions, and nothing was checked.
    source = ("import {{ readFileSync }} from 'node:fs';\n\nexport function rate(country: string): number {{\n"
              "  const rates = JSON.parse(readFileSync('config/rates.json', 'utf8'));\n  return rates[country] ?? {other};\n}}\n")
    old, new = '{"hello": 7, "a": 9}', '{"hello": 7, "a": 8}'
    repo = make_repo({"src/rate.ts": source.format(other=0), "config/rates.json": old, "api/package.json": '{"type": "module"}',
                      "api/src/rate.ts": source.format(other=0), "api/config/rates.json": old},
                     {"src/rate.ts": source.format(other="0.0"), "config/rates.json": new,
                      "api/src/rate.ts": source.format(other=1)})  # npm runs a package's scripts in the package's own folder
    found = _proven(_check(repo))
    assert found["src/rate.ts:rate"] == ('rate("a")', "returned 9", "returned 8")
    assert found["api/src/rate.ts:rate"][1:] == ("returned 0", "returned 1")


def test_code_that_ends_the_process_or_lets_an_error_escape_costs_no_other_function_its_check(make_repo):
    # A command-line tool's main() ends the process as it is called: the functions after it weren't run at all, and counted as checked.
    source = ("export function main(args: string[]): void {{\n  if (args.length < 3) process.exit({code});\n}}\n\n"
              "export async function save(name: string): Promise<string> {{\n  Promise.reject(new Error('lost: ' + name));\n"
              "  return name + '{mark}';\n}}\n\nexport function stop(name: string): void {{\n"
              "  setImmediate(() => {{ throw new Error('later: ' + name + '{mark}'); }});\n}}\n\n"
              "export function price(units: number): number {{\n  return units * {rate};\n}}\n")
    repo = make_repo({"src/cli.ts": source.format(code=1, mark="", rate=2)}, {"src/cli.ts": source.format(code=2, mark="!", rate=3)})
    result = _check(repo)
    found = _proven(result)
    assert set(found) == {"src/cli.ts:price", "src/cli.ts:main"}, (found, result.notes)  # save and stop fail as they did
    assert found["src/cli.ts:price"] == ("price(2)", "returned 4", "returned 6")
    assert found["src/cli.ts:main"] == ("main([])", "ended the process with exit code 1", "ended the process with exit code 2")
    assert result.stats.functions == 4
