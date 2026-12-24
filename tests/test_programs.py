"""The programs your code starts while llmproof calls it (_programs.py): none of them starts, but for those that only look, and what
your code asks for is noted."""

from __future__ import annotations

import asyncio
import functools
import io
import os
import platform
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import types
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from llmproof import _programs
from llmproof._programs import PID, Programs

PIPE = subprocess.PIPE
PYTHON = [sys.executable, "mark.py"]  # which leaves a file behind if it does start
AS_TEXT = subprocess.list2cmdline(PYTHON)


def _guard(folder: Path, monkeypatch) -> list:
    """The stand-ins, in place until the test ends, for code that runs in this folder. Gives the list its commands go to."""
    monkeypatch.chdir(folder)
    _programs.install(folder, functools.partial(monkeypatch.setattr, raising=False))
    return Programs.again()


@pytest.fixture
def project(tmp_path, monkeypatch):
    folder = tmp_path / "project"
    (folder / "web").mkdir(parents=True)
    (folder / "mark.py").write_text("open('it-ran', 'w').close()\n", encoding="utf-8")
    _guard(folder, monkeypatch)
    yield folder
    assert not list(tmp_path.rglob("it-ran"))


async def _soon(command, **options):
    start = asyncio.create_subprocess_shell if isinstance(command, str) else asyncio.create_subprocess_exec
    return await start(*([command] if isinstance(command, str) else command), **options)


async def _waited(command) -> int:
    return await (await _soon(command)).wait()


# ---------------------------------------------------------------- none of them starts

STARTS = {
    "run": lambda: subprocess.run(PYTHON).returncode,
    "call": lambda: subprocess.call(PYTHON),
    "check_call": lambda: subprocess.check_call(PYTHON),
    "Popen": lambda: subprocess.Popen(PYTHON).wait(),
    "a generator": lambda: subprocess.run(word for word in PYTHON).returncode,
    "bytes": lambda: subprocess.run([os.fsencode(word) for word in PYTHON]).returncode,
    "a path": lambda: subprocess.run([Path(PYTHON[0]), Path(PYTHON[1])]).returncode,
    "a shell": lambda: subprocess.run(AS_TEXT, shell=True).returncode,
    "os.system": lambda: os.system(AS_TEXT),
    "os.popen": lambda: os.popen(AS_TEXT).close() or 0,
    "os.spawnl": lambda: os.spawnl(os.P_WAIT, sys.executable, "python", "mark.py"),
    "os.spawnv, no wait": lambda: os.spawnv(os.P_NOWAIT, sys.executable, ["python", "mark.py"]) - PID,
    "asyncio": lambda: asyncio.run(_waited(PYTHON)),
    "asyncio, a shell": lambda: asyncio.run(_waited(AS_TEXT)),
}


@pytest.mark.parametrize("way", STARTS)
def test_no_program_your_code_starts_does_start_whichever_way_it_does(project, way):
    assert STARTS[way]() == 0
    assert Programs.told == ["python mark.py"] and Programs.asked and not Programs.unknown


@pytest.mark.skipif(os.name == "nt", reason="Windows has neither")
def test_nor_one_a_process_forks_off_or_spawns(project):
    assert os.waitpid(os.posix_spawn(sys.executable, ["python", "mark.py"], os.environ), 0) == (PID, 0)
    assert os.spawnvp(os.P_WAIT, sys.executable, ["python", "mark.py"]) == 0
    child = os.fork()
    if not child:
        os.execv(sys.executable, ["python", "mark.py"])
    assert os.waitpid(child, 0) == (child, 0)  # it ended, as the program would have


def test_a_process_that_would_become_a_program_ends_as_it_would_have(project):
    assert isinstance(os.execv, _programs._StandIn)  # or this process would become it
    with pytest.raises(SystemExit) as ended:
        os.execv(sys.executable, ["python", "mark.py"])
    assert ended.value.code == 0 and Programs.told == ["python mark.py"]


def test_the_stand_ins_are_gone_when_a_test_ends(tmp_path):
    (tmp_path / "ends.py").write_text("raise SystemExit(3)\n", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        _guard(tmp_path, patch)
        assert subprocess.run([sys.executable, "ends.py"]).returncode == 0
    assert subprocess.run([sys.executable, "ends.py"], cwd=tmp_path).returncode == 3
    assert not hasattr(subprocess.CompletedProcess, "stdout")


def test_a_name_your_module_has_for_one_of_pythons_own_functions_gets_its_stand_in_too(tmp_path, monkeypatch):
    mine = types.ModuleType("mine")
    mine.start, mine.end, mine.found, mine.shown = os.system, os.kill, shutil.which, webbrowser.open
    monkeypatch.setitem(sys.modules, "mine", mine)
    with pytest.MonkeyPatch.context() as patch:
        told = _guard(tmp_path, patch)
        _guard(tmp_path, patch)  # in place already
        assert mine.start("git push") == 0 and mine.end(100, 15) is None and mine.shown("x") and mine.found("git")
        assert Programs.told == ["git push", "kill -TERM 100", "open x in a browser"] and not told
    assert mine.start is os.system and mine.end is os.kill and mine.found is shutil.which and not Programs.on


@pytest.mark.parametrize("given", [
    dict(args=[None]), dict(args=["x", None]), dict(args=["x", 5]), dict(args=5), dict(args=None), dict(args=["x\0y"]), dict(args=[]),
    dict(args=[sys.executable], cwd="nowhere"), dict(args=["x"], env={"A": 1})], ids=str)
def test_a_command_no_machine_could_start_raises_as_it_does_for_you(tmp_path, monkeypatch, given):
    monkeypatch.chdir(tmp_path)
    raised = []
    for guarded in (False, True):
        if guarded:
            _guard(tmp_path, monkeypatch)
        with pytest.raises(Exception) as error:
            subprocess.Popen(**given)
        raised.append(error.type)
    assert raised[0] is raised[1] and not Programs.told, raised


@pytest.mark.skipif(os.name == "nt", reason="Windows finds the program at the start of the text")
def test_a_text_no_shell_reads_is_the_name_of_a_program(project):
    with pytest.raises(FileNotFoundError):
        subprocess.run("git push")
    assert not Programs.told


# ---------------------------------------------------------------- a command, as text

@pytest.mark.parametrize("command, told", [
    (["git", "push", "origin", "main"], ["git push origin main"]),
    (["git", "commit", "-m", "a fix"], ["git commit -m 'a fix'"]),
    ("git push && git push --tags", ["git push", "git push --tags"]),
    ("make\nmake install", ["make", "make install"]),
    ("cat a.txt | sort -u > b.txt", ["cat a.txt", "sort -u"]),
    ("DEBUG=1 make test 2>&1", ["make test"]),
    ("cd web && npm run build", ["cd web && npm run build"]),
    ("cd web", ["cd web"]),
    ("echo 'a; b' \"c | d\"", ["echo 'a; b' 'c | d'"]),
    (["bash", "-c", "docker pull x; docker run x"], ["docker pull x", "docker run x"]),
])
def test_what_your_code_asks_for_is_noted_as_text(project, command, told):
    subprocess.run(command, shell=isinstance(command, str))
    assert Programs.told == told


def test_a_long_command_is_cut_and_still_told_from_any_other(project):
    for last in "ab":
        subprocess.run(["psql", "-c", "x" * 5000 + last])
        subprocess.run(["mail"], input="y" * 5000 + last, text=True)
    assert len(set(Programs.told)) == 4 and all(len(command) < 1000 for command in Programs.told)
    assert Programs.told[0].startswith("psql -c xxx") and "xxx... (5009 characters, " in Programs.told[0]
    Programs.again()
    for _ in range(1100):
        subprocess.run(["x"], input=b"y")
    assert len(Programs.told) == 1000


def test_a_command_reads_alike_on_every_machine(project):
    made = tempfile.mkdtemp()
    os.rmdir(made)
    git = "C:\\Program Files\\Git\\cmd\\git.exe" if os.name == "nt" else "/usr/local/bin/git"
    subprocess.run([git, "add", str(project / "data" / "a.csv"), "--file=" + str(project / "b.csv"), str(project)])
    subprocess.run([str(project / "tools" / "build"), made + "/out", str(Path.home() / ".cache" / "x")], cwd=project / "web")
    assert Programs.told == ["git add data/a.csv --file=b.csv .", "cd web && tools/build '<temp>/tmp/out' '~/.cache/x'"]


def test_what_your_code_writes_to_a_program_is_part_of_what_it_asks_for(project):
    subprocess.run(["git", "commit", "-F", "-"], input="a fix\n", text=True)
    with subprocess.Popen(["sort"], stdin=PIPE) as process:
        process.stdin.write(b"b ")
        process.stdin.write(b"a")

    async def main():
        process = await _soon(["wc"], stdin=PIPE)
        process.stdin.write(b"c")
        await process.stdin.drain()
        process.stdin.close()
        await process.wait()

    asyncio.run(main())
    assert Programs.told == ["git commit -F - <<< a fix\n", "sort <<< b a", "wc <<< c"] and not Programs.unknown


def test_how_your_code_asked_is_noted_too(project):
    subprocess.run("git push", shell=True)
    assert not Programs.how
    subprocess.run("rm *.pyc", shell=True)
    assert Programs.how == {"shell"}
    Programs.again()
    with ThreadPoolExecutor(2) as pool:
        assert [done.returncode for done in pool.map(subprocess.run, [["a"], ["b"]])] == [0, 0]
    assert sorted(Programs.told) == ["a", "b"] and Programs.how == {"thread"}


# ---------------------------------------------------------------- those that only look

LOOKS = """git status --porcelain|git -C sub log -1 --format=%H|git rev-parse HEAD|git -c core.quotepath=off ls-files|git --no-pager diff
git config user.name|git config --global --get user.email|git config --list|git config --get-regexp alias.*|git branch|git branch -a
git branch --show-current|git branch --contains HEAD|git branch --format=%(refname) --merged main|git tag|git tag -l v*|git remote -v
git tag --sort=-creatordate --list|git tag --points-at HEAD|git remote|git remote get-url origin|git symbolic-ref --short HEAD
git --version|node --version|node -v|java -version|uname -a|nproc|whoami|nvidia-smi --query-gpu=name --format=csv|nvidia-smi
which git|pkg-config --cflags cairo""".replace("\n", "|").split("|")
CHANGES = """git push|git|git add .|git commit -m x|git config user.name me|git config --global --add x.y z|git config --unset x.y
git branch new|git branch -d old|git branch -v new|git branch -m a b|git branch --edit-description|git tag v1|git tag -d v1|git tag -a v1
git tag --sort=x v1|git remote add x y|git remote remove x|git symbolic-ref HEAD refs/heads/x|git diff --output=x|git log --output x
git -c alias.x=!rm x|git -c core.pager=x log|git --exec-path=x status|git stash|git fetch|git gc|hostname new|node app.js|node -v x
nvidia-smi -pl 100|nvidia-smi --gpu-reset|rm --help|./deploy.sh --version|tools/deploy --version|uname x|python -c x|id -u; rm x
grep -O x""".replace("\n", "|").split("|")


@pytest.mark.parametrize("command", LOOKS)
def test_a_program_that_only_looks_is_told_from_one_that_changes_something(command):
    assert _programs._only_looks(command.split())


@pytest.mark.parametrize("command", CHANGES)
def test_a_program_that_may_change_something_is_never_one_that_only_looks(command):
    assert not _programs._only_looks(command.split())


def test_one_that_only_looks_starts_in_your_projects_folder(make_repo, monkeypatch):
    repo = make_repo({"app.py": "x = 1\n", "web/a.js": ""}, {"app.py": "x = 2\n"})
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout
    index = (repo / ".git" / "index").stat().st_mtime_ns
    _guard(repo, monkeypatch)
    began = []
    monkeypatch.setattr(Programs, "began", staticmethod(lambda *given: began.append(given)))  # its end is asyncio's to see
    os.utime(repo / "app.py")  # which has git status write its index anew
    assert subprocess.check_output("git rev-parse HEAD", shell=True, text=True) == head
    assert subprocess.run(["git", "rev-parse", "--show-prefix"], cwd="web", capture_output=True, text=True).stdout == "web/\n"
    assert subprocess.run(["git", "status", "--porcelain"], capture_output=True).stdout.strip() == b"M app.py"
    assert subprocess.run(["git", "-C", "nowhere", "log"], stderr=PIPE).returncode == 128

    async def main():
        return await (await _soon(["git", "rev-parse", "HEAD"], stdout=PIPE)).communicate()

    assert asyncio.run(main())[0].decode() == head
    assert not Programs.told and not Programs.unknown
    assert [(process.wait(), program) for process, program in began[-2:]] == [(128, "git"), (0, "git")]
    assert Programs.looked[:3] == ["git rev-parse HEAD", "cd web && git rev-parse --show-prefix", "git status --porcelain"]
    assert (repo / ".git" / "index").stat().st_mtime_ns == index
    subprocess.run(["git", "commit", "-am", "x"])
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], text=True) == ""  # not what it would be after that commit
    assert Programs.unknown == "git" and Programs.told == ["git commit -am x"]


def test_one_that_only_looks_and_isnt_here_has_said_nothing(project):
    assert subprocess.run(["llmproof-not-here", "--version"], capture_output=True, text=True).stdout == ""
    assert Programs.unknown == "llmproof-not-here" and not Programs.told and Programs.looked == ["llmproof-not-here --version"]


def test_none_of_your_projects_own_programs_starts_whatever_its_name(project, monkeypatch):
    name = "node.exe" if os.name == "nt" else "node"
    shutil.copyfile(sys.executable, project / name)
    (project / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(project))
    assert subprocess.run(["node", "--version"], capture_output=True).stdout == b"" and Programs.unknown == "node"


def test_python_itself_still_learns_about_the_system_it_is_on(tmp_path, monkeypatch):
    platform._uname_cache = None  # what it has learnt already
    _guard(tmp_path, monkeypatch)
    monkeypatch.setattr(platform, "_uname_cache", None)
    assert platform.uname().system and not Programs.asked


def test_a_package_gets_the_programs_it_asks_for_as_it_loads_and_none_later(project, monkeypatch):
    package = project / ".venv" / "site-packages" / "needs_git_here.py"
    package.parent.mkdir(parents=True)
    (project / "ends.py").write_text("raise SystemExit(3)\n", encoding="utf-8")
    package.write_text("import subprocess\nimport sys\n\nCODE = subprocess.run([sys.executable, 'ends.py']).returncode\n\n\n"
                       "def push(run=subprocess.run):\n    return run(['git', 'push']).returncode\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(package.parent))
    import needs_git_here

    assert needs_git_here.CODE == 3 and not Programs.asked
    assert needs_git_here.push() == 0
    assert Programs.told == ["git push"] and Programs.how == {"package"}


# ---------------------------------------------------------------- what a program would have said

async def _heard(how, **options):
    return await how(await _soon(["x"], stdout=PIPE, **options))


def _from_its_descriptor(process) -> bytes:
    return os.read(process.stderr.fileno(), 10)


async def _lines(process):
    return [line async for line in process.stdout]


ASKS = {
    "what run gives": lambda: subprocess.run(["x"], capture_output=True).stdout,
    "what run gives, as text": lambda: subprocess.run(["x"], capture_output=True, text=True).stderr,
    "check_output": lambda: subprocess.check_output(["x"]),
    "getoutput": lambda: subprocess.getoutput("x"),
    "communicate": lambda: subprocess.Popen(["x"], stdout=PIPE, text=True).communicate()[0],
    "read": lambda: subprocess.Popen(["x"], stdout=PIPE).stdout.read(),
    "read, unbuffered": lambda: subprocess.Popen(["x"], stdout=PIPE, bufsize=0).stdout.read(5),
    "each line": lambda: "".join(subprocess.Popen(["x"], stdout=PIPE, text=True).stdout),
    "os.popen": lambda: os.popen("x").read(),
    "its descriptor": lambda: _from_its_descriptor(subprocess.Popen(["x"], stderr=PIPE)),
    "asyncio, communicate": lambda: asyncio.run(_heard(lambda process: process.communicate()))[0],
    "asyncio, read": lambda: asyncio.run(_heard(lambda process: process.stdout.read())),
    "asyncio, readline": lambda: asyncio.run(_heard(lambda process: process.stdout.readline())),
    "asyncio, each line": lambda: b"".join(asyncio.run(_heard(_lines))),
}


@pytest.mark.parametrize("way", ASKS)
def test_once_your_code_looks_at_what_a_program_said_nothing_after_it_is_noted(project, way):
    assert ASKS[way]() in ("", b"")
    assert Programs.unknown == "x" and Programs.told == ["x"]
    subprocess.run(["y"], input=b"z")
    assert Programs.told == ["x"] and Programs.unknown == "x"


def test_whether_a_program_is_done_yet_nobody_knows(project):
    assert subprocess.Popen(["x"]).poll() == 0 and Programs.unknown == "x"


@pytest.mark.parametrize("asks", [
    lambda: subprocess.run(["x"], check=True, capture_output=True).returncode,
    lambda: subprocess.Popen(["x"]).communicate(timeout=5),
    lambda: subprocess.Popen(["x"], stdout=PIPE).__exit__(None, None, None),
    lambda: subprocess.Popen(["x"], stdout=PIPE, stderr=PIPE).stdout.close(),
    lambda: [subprocess.Popen(["x"]).terminate(), subprocess.Popen(["x"]).kill(), subprocess.Popen(["x"]).send_signal(signal.SIGTERM)],
    lambda: os.kill(subprocess.Popen(["x"]).pid, signal.SIGTERM)],
    ids=["run", "communicate", "with", "close", "terminate", "kill"])
def test_your_code_that_never_looks_at_the_answer_is_all_known(project, asks):
    asks()
    assert not Programs.unknown and set(Programs.told) == {"x"}


async def _talks_on(process):
    await process.communicate()  # to have the program end


def test_nor_is_what_a_statement_of_its_own_gives_an_answer_your_code_looks_at(project):
    subprocess.check_output(["x"])
    subprocess.Popen(["x"], stdout=PIPE, text=True).communicate()
    process = subprocess.Popen(["x"], stdin=PIPE, stdout=PIPE, stderr=PIPE)
    process.communicate(b"text")
    asyncio.run(_heard(_talks_on))
    assert not Programs.unknown and Programs.told == ["x", "x", "x <<< text", "x"] and not Programs.questions()
    said = subprocess.check_output(["x"])
    assert Programs.unknown == "x" and not said


def test_the_commands_whose_answer_your_code_reads_are_known(project):
    subprocess.run(["git", "push"])
    assert not Programs.questions()
    subprocess.run(["convert", "a.png", "b.jpg"])
    piped = subprocess.run("ps aux | grep x", shell=True, capture_output=True)
    assert not Programs.questions()
    assert not piped.stdout and Programs.questions() == ["ps aux", "grep x"]
    assert not subprocess.check_output(["docker", "ps"]) and Programs.questions() == ["ps aux", "grep x"]  # what follows isn't known
    Programs.again()
    assert not Programs.questions()
    subprocess.run(["make"])
    Programs.looks_at(str(project / "a.o"), False)
    assert Programs.unknown == "make" and not Programs.questions()  # it reads what one was to make


def test_a_program_that_reads_what_another_said_is_no_look_of_your_codes(project):
    # as Python's documentation has it for "dmesg | grep hda"
    first = subprocess.Popen(["dmesg"], stdout=PIPE)
    second = subprocess.Popen(["grep", "hda"], stdin=first.stdout, stdout=PIPE)
    first.stdout.close()
    assert Programs.told == ["dmesg", "grep hda"] and not Programs.unknown
    assert second.communicate()[0] == b"" and Programs.unknown == "grep"


LOOKED_AT = {  # what your code looks at after a program: (the command, the file or folder, whether it is there, the answer unknown)
    "what isn't there": ("convert a.png b.jpg", "b.jpg", False, True),
    "anything else that isn't there": ("make", "bin/tool", False, True),
    "a file the program was told of": ("sed -i s/a/b/ data/a.txt", "data/a.txt", True, True),
    "one in a folder it was told of": ("prettier --write web/src", "web/src/a.js", True, True),
    "one it was told of after a =": ("tool --out=web/a.js", "web/a.js", True, True),
    "one a shell was to write to": ("tool > 'web/b c.txt'", "web/b c.txt", True, True),
    "one git was to write": ("git log -1 > web/log.txt", "web/log.txt", True, True),
    "what it wasn't told of": ("sed -i s/a/b/ data/a.txt", "data/b.txt", True, False),
    "a name that only starts so": ("sed -i s/a/b/ data/a", "data/a.txt", True, False),
    "your project's own files": ("black .", "app.py", True, False),
    "what isn't there, outside your project": ("make", os.path.abspath(os.sep + "llmproof-not-here"), False, False),
    "what isn't there, in the temporary folder": ("make", "<temp>/llmproof-not-here", False, True),
    "a program that makes no file": ("git push origin main", "web/out", False, False),
    "one that only says something": ("notify-send done > /dev/null 2>&1", "web/out", False, False),
}


@pytest.mark.parametrize("case", LOOKED_AT)
def test_a_file_a_program_was_to_make_or_change_is_an_answer_too(project, case):
    command, path, there, unknown = LOOKED_AT[case]
    Programs.looks_at(str(project / "b.jpg"), False)
    assert not Programs.unknown  # no program was asked for yet
    subprocess.run(command, shell=True)
    Programs.looks_at(str(project / path.replace("<temp>", tempfile.gettempdir())), there)
    assert bool(Programs.unknown) is unknown, Programs.paths


def test_so_is_what_a_folder_holds_that_a_program_was_to_write_in(project):
    subprocess.run(["pdftoppm", "doc.pdf", "web/page"])
    Programs.looks_at(str(project / "web"), True)
    assert not Programs.unknown  # that the folder is there is no news
    Programs.looks_at(str(project), True, inside=True)
    assert Programs.unknown == "pdftoppm"
    Programs.again()
    subprocess.run(["make"], cwd="web")
    Programs.looks_at(str(project / "web" / "a.o"), True)
    assert Programs.unknown == "make"
    Programs.again(1)
    subprocess.run(["make"])
    Programs.looks_at(str(project / "web" / "a.o"), False)
    assert not Programs.unknown  # it failed, and so made nothing


def test_nothing_of_llmproofs_is_left_on_what_your_code_is_given(project):
    process = subprocess.Popen(["x"], stdout=PIPE)
    assert not [name for name in vars(process) if "llmproof" in name] and process.pid == PID
    process.communicate()


def test_what_run_gives_can_be_handed_on_as_it_is(project):
    done = subprocess.run(["x"], capture_output=True, text=True)
    assert done.args == ["x"] and not Programs.unknown
    assert repr(done) == "CompletedProcess(args=['x'], returncode=0, stdout='', stderr='')" and Programs.unknown == "x"
    assert not hasattr(object.__new__(subprocess.CompletedProcess), "stdout")
    mine = subprocess.CompletedProcess(["x"], 0, stdout="said")  # one your code makes itself
    assert mine.stdout == "said" and mine.stderr is None


# ---------------------------------------------------------------- when one fails, or isn't installed

def test_a_program_that_fails_says_so_and_nothing_about_it_is_unknown(project):
    Programs.again(1)
    done = subprocess.run(["x"], capture_output=True, text=True)
    assert (done.returncode, done.stdout, done.stderr) == (1, "", "error: made to fail by llmproof\n")
    assert subprocess.run("x", shell=True, stdout=PIPE, stderr=subprocess.STDOUT).stdout == _programs.SAID
    with open(project / "log", "wb") as log:
        subprocess.run(["x"], stderr=log)
    assert (project / "log").read_bytes() == _programs.SAID
    with pytest.raises(subprocess.CalledProcessError):
        subprocess.check_output(["git", "rev-parse", "HEAD"])  # those that only look too
    assert subprocess.Popen(["x"], stderr=subprocess.STDOUT).wait() == 1
    assert os.system("x") == (1 if os.name == "nt" else 256)
    assert asyncio.run(_heard(lambda process: process.communicate(), stderr=PIPE)) == (b"", _programs.SAID)
    assert Programs.told == ["x"] * 6 and Programs.looked == ["git rev-parse HEAD"] and not Programs.unknown


async def _code(process) -> int:
    code = await process.wait()
    return code


async def _its_returncode(process) -> int:
    await process.wait()
    return process.returncode


CHECKS = {
    "run": lambda: subprocess.run(["x"]).returncode,
    "run, check": lambda: subprocess.run(["x"], check=True),
    "check_returncode": lambda: subprocess.run(["x"]).check_returncode(),
    "check_output": lambda: subprocess.check_output(["x"]),
    "check_call": lambda: subprocess.check_call(["x"]),
    "call": lambda: subprocess.call(["x"]),
    "wait": lambda: subprocess.Popen(["x"]).wait(),
    "poll": lambda: subprocess.Popen(["x"]).poll(),
    "returncode": lambda: subprocess.Popen(["x"]).returncode,
    "os.system": lambda: os.system("x"),
    "os.waitpid": lambda: os.waitpid(subprocess.Popen(["x"]).pid, 0),
    "os.spawnl": lambda: os.spawnl(os.P_WAIT, "x", "x"),
    "asyncio": lambda: asyncio.run(_heard(_code)),
    "asyncio, returncode": lambda: asyncio.run(_heard(_its_returncode)),
    "asyncio, a task": lambda: asyncio.run(_heard(lambda process: asyncio.ensure_future(process.wait()))),
}


@pytest.mark.parametrize("way", CHECKS)
def test_your_code_that_looks_at_how_a_program_ended_checks_whether_it_failed(project, way):
    Programs.again(1)
    try:
        CHECKS[way]()
    except subprocess.CalledProcessError:
        pass
    assert Programs.told == ["x"] and Programs.how == {"checked"}
    Programs.again()
    CHECKS[way]()
    assert not Programs.how  # one that did what it was asked


async def _waits(process) -> None:
    await process.wait()


def test_your_code_that_never_does_checks_nothing(project):
    Programs.again(1)
    subprocess.run(["x"])
    subprocess.call(["x"])
    os.system("x")
    process = subprocess.Popen(["x"], stdout=PIPE)
    process.communicate()
    process.wait()
    process.poll()
    with subprocess.Popen(["x"]):
        pass
    asyncio.run(_heard(_waits))
    asyncio.run(_heard(_talks_on))
    assert subprocess.run(["x"], capture_output=True).stdout == b"" and not Programs.how, Programs.how


def test_a_program_that_isnt_installed_is_not_found(project):
    Programs.again(None)
    for start in (lambda: subprocess.run(["x"]), lambda: subprocess.run(["git", "--version"]), lambda: asyncio.run(_waited(["x"]))):
        with pytest.raises(FileNotFoundError):
            start()
    assert subprocess.run("x", shell=True).returncode == (1 if os.name == "nt" else 127)
    assert shutil.which("git") is None and shutil.which(sys.executable) is None
    assert webbrowser.open("https://example.com") is False
    if os.name == "nt":
        with pytest.raises(FileNotFoundError):
            os.spawnv(os.P_WAIT, "x", ["x"])
    else:
        assert os.spawnv(os.P_WAIT, "x", ["x"]) == 127


def test_whether_a_program_is_here_your_code_is_told_as_it_is(project, monkeypatch):
    noted = []
    monkeypatch.setattr(Programs, "note", staticmethod(lambda program, missed=False: noted.append((program, missed))))
    assert shutil.which("llmproof-not-here") is None and shutil.which("git")
    subprocess.run(["llmproof-not-here"])
    assert noted == [("llmproof-not-here", True), ("git", False), ("llmproof-not-here", False)]


# ---------------------------------------------------------------- the processes of others, and what else opens a program

def _killed(monkeypatch) -> list:
    """What the system itself would have been asked, had anything here got that far."""
    asked: list = []
    for name in ("kill", "killpg"):
        if hasattr(os, name):
            monkeypatch.setattr(os, name, lambda *given, name=name: asked.append((name, *given)))
    return asked


def test_no_process_but_your_codes_own_is_ended(tmp_path, monkeypatch):
    asked = _killed(monkeypatch)
    told = _guard(tmp_path, monkeypatch)
    os.kill(100, signal.SIGTERM)
    os.kill(-1, 9)
    with pytest.raises(TypeError, match="cannot be interpreted as an integer"):
        os.kill(None, 9)
    assert told == ["kill -TERM 100", "kill -9 -1" if os.name == "nt" else "kill -KILL -1"] and not asked
    Programs.own.add(77)
    os.kill(77, 9)
    os.kill(os.getpid(), 9)
    assert asked == [("kill", 77, 9), ("kill", os.getpid(), 9)] and len(told) == 2
    Programs.own.clear()
    if os.name == "nt":
        os.kill(200, 0)  # which ends a process there
        assert told[2:] == ["kill -CTRL_C_EVENT 200"]
    else:
        os.kill(200, 0)
        os.killpg(os.getpgid(PID), 9)  # the group of one that never started
        os.killpg(300, 9)
        assert asked[2:] == [("kill", 200, 0)] and told[2:] == ["kill -KILL -300"]
    Programs.again(1)
    with pytest.raises(ProcessLookupError):
        os.kill(100, signal.SIGTERM)


PSUTIL = """ENDED = []


class Process:
    def __init__(self, pid):
        self.pid = pid

    def kill(self):
        ENDED.append(self.pid)

    suspend = resume = terminate = kill

    def send_signal(self, sig):
        ENDED.append((self.pid, sig))
"""


@pytest.mark.parametrize("already", [False, True])
def test_nor_through_psutil(project, monkeypatch, tmp_path, already):
    (tmp_path / "psutil.py").write_text(PSUTIL, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "psutil", raising=False)
    if already:
        monkeypatch.undo()
        monkeypatch.syspath_prepend(str(tmp_path))
        monkeypatch.delitem(sys.modules, "psutil", raising=False)
        import psutil  # noqa: F401
        _guard(project, monkeypatch)
    monkeypatch.setitem(sys.modules, "llmproof._programs", _programs)
    import psutil

    psutil.Process(100).kill()
    psutil.Process(100).send_signal(15)
    psutil.Process(PID).terminate()
    psutil.Process(os.getpid()).suspend()
    assert Programs.told == ["kill 100", "kill '(send_signal)' 100"] and psutil.ENDED == [os.getpid()]
    monkeypatch.setattr(Programs, "on", False)  # the test that has the stand-ins ends, and one of yours goes on with psutil
    psutil.Process(100).kill()
    assert psutil.ENDED == [os.getpid(), 100]
    monkeypatch.delitem(sys.modules, "psutil")


def test_no_page_opens_in_your_browser(project):
    assert webbrowser.open("https://example.com/?a=1&b=2") and webbrowser.open_new_tab("https://example.com")
    assert Programs.told == ["open 'https://example.com/?a=1&b=2' in a browser", "open https://example.com in a browser"]


@pytest.mark.skipif(os.name != "nt", reason="only Windows has it")
def test_nor_a_file_in_the_program_windows_opens_it_with(project):
    os.startfile("mark.py")
    os.startfile("https://example.com", "print")
    with pytest.raises(FileNotFoundError):
        os.startfile("nothing.pdf")
    assert Programs.told == ["start mark.py", "start https://example.com '(print)'"]


def test_a_stand_in_for_what_is_written_in_c_is_no_method_of_a_class_that_holds_it(project):
    class Runner:
        start = os.system

    assert Runner().start("make") == 0 and Programs.told == ["make"]
    assert shlex.split(Programs.told[0]) == ["make"] and isinstance(io.StringIO(), io.TextIOBase)
