"""What your code asks other programs for, compared between its two versions: none of them starts (_programs.py), and a command that
changed is a change of behaviour like any other."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from llmproof import outcomes as oc
from llmproof.engine import Options, check
from llmproof.keep import keep
from test_files import _by_hand
from test_lacks import _ran

MARK = "open('it-ran', 'w').close()\n"  # a program that leaves a file behind if it does start

# ---------------------------------------------------------------- what a call's record holds

RECORDED = '''import logging
import os
import shutil
import subprocess
import sys
import tempfile
from os import system
from pathlib import Path


def runs():
    return subprocess.run([sys.executable, "mark.py"]).returncode


def by_its_own_name():
    return system("git push && git push --tags")


def answer():
    out = subprocess.check_output([sys.executable, "mark.py"], text=True)
    subprocess.run(["never", "noted", out])
    return out


def nobody_reads_it():
    subprocess.check_output(["git", "push"])
    subprocess.Popen(["make"], stdout=subprocess.PIPE).communicate()
    return subprocess.run(["x"], capture_output=True).returncode


def piped():
    return subprocess.check_output("ps aux | grep python", shell=True, text=True)


def made():
    subprocess.run(["convert", "a.png", "b.jpg"])
    return os.path.getsize("b.jpg")


def changed():
    subprocess.run(["sed", "-i", "s/a/b/", "kept.txt"])
    return Path("kept.txt").read_text()


def listed():
    subprocess.run(["pdftoppm", "a.pdf", "data/page"])
    return sorted(os.listdir("data"))


def in_a_temporary_folder():
    with tempfile.TemporaryDirectory() as folder:
        subprocess.run(["tool", "-o", folder + "/out"])
        return os.path.exists(folder + "/out")


def removed():
    subprocess.run(["tool", "-o", "out"])
    os.remove("out")


def writes():
    subprocess.run(["make"])
    with open("build.log", "w") as log:
        log.write("done")
    os.makedirs("out/a", exist_ok=True)
    shutil.copy("kept.txt", "out/a/copy.txt")
    logging.getLogger("x").addHandler(logging.FileHandler("out/a/x.log"))
    return Path("other.txt").read_text()


def ends():
    os.kill(4000000, 9)


def by_its_number():
    os.waitpid(subprocess.Popen(["x"]).pid, 0)
    raise ProcessLookupError(subprocess.Popen(["x"]).pid)


def looks():
    return subprocess.run([sys.executable, "--version"], capture_output=True).returncode


def refused():
    return subprocess.run(["git", "push", None])


def asks(word, kind="commit"):
    return subprocess.run(["probe", word, "--of=" + kind], capture_output=True).stdout


def nothing():
    return 1
'''


def _asked(outcome: dict) -> tuple:
    return outcome.get("ran", {}).get("told"), [lack[:2] for lack in outcome.get("lacks") or []]


def test_a_call_says_which_programs_it_asked_for_and_none_of_them_started(tmp_path):
    files = {"app.py": RECORDED, "mark.py": MARK, "kept.txt": "a", "other.txt": "b", "data/a.txt": ""}
    names = [line[4:-3] for line in RECORDED.splitlines() if line.startswith("def ") and line.endswith("():")]
    ran = _ran(tmp_path / "project", files, {name: [[]] for name in names})
    assert {name: _asked(ran[name][0]) for name in names} == {
        "runs": (["python mark.py"], []),
        "by_its_own_name": (["git push", "git push --tags"], []),
        "answer": (["python mark.py"], [["answer", "python"]]),
        "nobody_reads_it": (["git push", "make", "x"], []),
        "piped": (["ps aux", "grep python"], [["answer", "grep"]]),
        "made": (["convert a.png b.jpg"], [["answer", "convert"]]),
        "changed": (["sed -i s/a/b/ kept.txt"], [["answer", "sed"]]),
        "listed": (["pdftoppm a.pdf data/page"], [["answer", "pdftoppm"]]),
        "in_a_temporary_folder": (["tool -o '<temp>/tmp/out'"], [["answer", "tool"]]),
        "removed": (["tool -o out"], [["answer", "tool"]]),
        "writes": (["make"], []),
        "ends": ([f"kill -{'9' if os.name == 'nt' else 'KILL'} 4000000"], []),
        "by_its_number": (["x", "x"], [["answer", "x"]]),
        "looks": (None, []), "refused": (None, []), "nothing": (None, []),
    }
    assert ran["looks"][0]["ran"] == {"looked": ["python --version"]} and ran["looks"][0]["r"] == {"v": 0}
    assert ran["refused"][0]["deliberate"] is False and ran["refused"][0]["at"][0].endswith("app.py")  # a mistake of that line
    assert "ran" not in ran["nothing"][0] and not list(tmp_path.rglob("it-ran"))
    read = {name: ran[name][0]["ran"].get("read") for name in ("answer", "piped", "made", "by_its_number")}  # what it said, not made
    assert read == {"answer": ["python mark.py"], "piped": ["ps aux", "grep python"], "made": None, "by_its_number": None}


def test_a_word_the_caller_gave_is_told_from_the_codes_own(tmp_path):
    rows = [[{"v": "dd"}, {"v": "commit"}], [{"v": "x/rm it"}, {"v": "push"}], [{"v": "x"}, {"v": "commit"}]]
    ran = _ran(tmp_path / "project", {"app.py": RECORDED}, {"asks": rows})["asks"]
    assert [o["ran"]["read"] for o in ran] == [["probe dd --of=commit"], ["probe 'x/rm it' --of=push"], ["probe x --of=commit"]]
    assert [o["ran"]["given"] for o in ran] == [["dd"], ["it", "push", "rm", "x"], ["x"]]  # a default is the code's own
    assert [oc.questions(o) for o in ran] == [[], ["probe 'x/rm it' --of=push"], []]


def test_a_command_that_differs_from_one_call_to_the_next_is_said_to(tmp_path):
    source = ("import subprocess\nimport uuid\n\n\ndef tag(name: str) -> bool:\n"
              "    subprocess.run(['docker', 'tag', name, uuid.uuid4().hex])\n    return True\n")
    rows = [[{"v": "a"}], [{"v": "b"}]]
    ran = _ran(tmp_path / "project", {"app.py": source}, {"tag": rows}, repeat=1)
    assert [o["ran"]["how"] for o in ran["tag"]] == [["varies"], ["varies"]] and all(o["r"] == {"v": True} for o in ran["tag"])


def test_what_a_module_asks_for_as_it_loads_doesnt_start_either(tmp_path):
    source = ("import subprocess\nimport sys\n\nsubprocess.run([sys.executable, 'mark.py'])\n"
              "VERSION = subprocess.check_output([sys.executable, 'mark.py'], text=True)\n\n\ndef version() -> str:\n    return VERSION\n")
    ran = _ran(tmp_path / "project", {"app.py": source, "mark.py": MARK}, {"version": [[]]})
    assert ran["version"][0]["r"] == {"v": ""} and ran["unsaid"] == "python" and not list(tmp_path.rglob("it-ran"))


# ---------------------------------------------------------------- which commands are the same

def _did(*told: str, how: tuple = (), answer: str = "", read: tuple = (), given: tuple = (), **more) -> dict:
    lacks = {"lacks": [["answer", answer]]} if answer else {}
    ran = {"told": list(told), "how": list(how), "read": list(read), "given": list(given)}
    return {"k": "ok", "r": {"v": None}, "ran": ran, **lacks, **more}


NOTHING: dict = {"k": "ok", "r": {"v": None}}
SAME = {
    "the same": (_did("git push"), _did("git push")),
    "this Python by another name": (_did("python3 -m pip install x"), _did("python -m pip install x")),
    "a module run as its program": (_did("pip install x", "pytest -q"), _did("python -m pip install x", "python3.12 -m pytest -q")),
    "a flag and its value": (_did("tool --out=a.txt"), _did("tool --out a.txt")),
    "its flags in another order": (_did("git commit --no-verify -m x"), _did("git commit -m x --no-verify")),
    "a flag's long name": (_did("git commit -m x -q"), _did("git commit --message x --quiet")),
    "the folder it runs in": (_did("git -C web pull"), _did("cd web && git pull")),
    "Compose's second version": (_did("docker-compose up -d"), _did("docker compose up -d")),
    "a page, by another program": (_did("xdg-open https://x.org"), _did("open https://x.org in a browser")),
    "a process ended by another way": (_did("kill -9 12", "kill 13"), _did("kill -KILL 12", "kill -TERM 13")),
    "what Python does itself now": (_did("rm -rf build", "git push"), _did("git push", wrote=["build"])),
    "what it did itself before": (_did("git push"), _did("mkdir -p out", "git push")),
    "ones that vary": (_did("tag a1"), _did("tag b2", how=("varies",))),
    "ones that threads ask for": (_did("a", "b", how=("thread",)), _did("b", "a", how=("thread",))),
    "one that no shell reads now": (_did("git commit -m its", how=("shell",)), _did("git commit -m 'it'\"'\"'s'")),
    "as far as either is known": (_did("a", answer="a"), _did("a", "b")),
    "as far as both are": (_did("a", "b", answer="b"), _did("a", answer="a")),
}
UNTOLD = {
    "none and none": (NOTHING, NOTHING),
    "a file it writes itself now": (_did("pandoc a.md -o a.html"), dict(NOTHING, wrote=["a.html"])),
    "a package that asks now": (_did("git clone x y"), _did("git clone -v -- x y", how=("package",))),
    "processes of its own that may ask": (_did("a", how=("others",)), _did("b", how=("others",))),
    "a question put another way": (_did("docker ps -q", answer="docker", read=("docker ps -q",)),
                                   _did("docker container ls -q", answer="docker", read=("docker container ls -q",))),
    "a question it didn't ask before": (NOTHING, _did("ffprobe a.mp4", answer="ffprobe", read=("ffprobe a.mp4",))),
    "a question Python answers now": (_did("pdftotext a.pdf -", answer="pdftotext", read=("pdftotext a.pdf -",)), NOTHING),
    "a question about what the caller named": (NOTHING, _did("ffprobe dd", answer="ffprobe", read=("ffprobe dd",), given=("dd",))),
    "what follows an answer": (_did("a", answer="a", read=("a",)), _did("b")),
}
OTHER = {
    "another word": (_did("git push"), _did("git push --force")),
    "one more": (_did("git add ."), _did("git add .", "git push")),
    "one fewer": (_did("git add .", "git push"), _did("git add .")),
    "none": (_did("notify-send done"), NOTHING),
    "none before": (NOTHING, _did("rm -rf /")),
    "one that does something, and says how it went": (_did("git push"), _did("git push --force", answer="git", read=("git push --force",))),
    "one the code itself has do something": (NOTHING, _did("docker rm rm", answer="docker", read=("docker rm rm",), given=("x",))),
    "one that came before a question": (_did("docker stop x", "docker ps", answer="docker", read=("docker ps",)),
                                        _did("docker kill x", "docker ps", answer="docker", read=("docker ps",))),
    "another order": (_did("git push", "npm publish"), _did("npm publish", "git push")),
    "two files the other way round": (_did("cp a b"), _did("cp b a")),
    "the order find reads its words in": (_did("find . -name x -delete"), _did("find . -delete -name x")),
    "a folder of its own": (_did("rm -rf build"), _did("rm -rf dist")),
    "another signal": (_did("kill -TERM 12"), _did("kill -KILL 12")),
    "a shell that reads what none read": (_did("git commit -m 'a; b'"), _did("git commit -m a", "b", how=("shell",))),
    "another first one, whatever came after": (_did("a", answer="a"), _did("b", answer="b")),
    "fewer than the other's known": (_did("a", "b", answer="b"), _did("a")),
    "what it writes to it": (_did("mail ada <<< hi"), _did("mail ada <<< hello")),
}


@pytest.mark.parametrize("case", SAME)
def test_the_same_commands_given_another_way_are_the_same(case):
    before, now = SAME[case]
    assert oc.asks_otherwise(before, now) is False


@pytest.mark.parametrize("case", UNTOLD)
def test_what_nobody_can_tell_proves_nothing(case):
    before, now = UNTOLD[case]
    assert oc.asks_otherwise(before, now) is None and oc.same_outcome(before, now) is not False


@pytest.mark.parametrize("case", OTHER)
def test_other_commands_are_told_from_them(case):
    before, now = OTHER[case]
    assert oc.asks_otherwise(before, now) is True and oc.same_outcome(before, now) is False


def test_a_result_that_rests_on_an_answer_nobody_gave_is_compared_by_its_commands_alone():
    one, other = _did("a", answer="a"), _did("a", answer="a")
    other["r"] = {"v": 5}
    assert oc.same_outcome(one, other) is None and oc.missing(one, other) == [["answer", "a"], ["answer", "a"]]
    assert oc.same_outcome(one, _did("b", answer="b")) is False
    lost = dict(_did("b"), lacks=[["file", "x"]])
    assert oc.same_outcome(one, lost) is None  # what it asked for came of a file that isn't here
    crashed = {"k": "raise", "x": ["builtins", "IndexError"], "at": [__file__, 1], "lacks": [["answer", "a"]], "ran": {"told": ["b"]}}
    assert not oc.crashes_where_it_returned(_did("a"), crashed, Path(__file__).parent)
    crashed.pop("lacks")
    assert oc.crashes_where_it_returned(_did("a"), crashed, Path(__file__).parent)
    assert not oc.is_crash(dict(crashed, unsaid="x"), Path(__file__).parent)  # a program its module asked for said nothing
    assert oc.missing(dict(one, lacks=[], unsaid="x"), dict(one, lacks=[], unsaid="x")) == []
    assert oc.missing(dict(one, lacks=[], unsaid="x"), dict(one, lacks=[])) == [["answer", "x"]]


@pytest.mark.parametrize("told, others, said", [
    (["git push"], ["git push --force"], "ran `git push`"),
    ([], ["git push"], "ran no program"),
    (["a", "b"], ["a"], "ran `a` and `b`"),
    (["a", "b", "c"], ["a"], "ran `a`, `b` and `c`"),
    (["a", "b", "c", "d"], ["a", "b", "x", "d"], "ran 4 programs, the 3rd `c`"),
    (["a", "b", "c"], ["a", "b", "c", "d"], "ran 3 programs, the last `c`"),
    (["a"], ["a", "b", "c", "d"], "ran `a`"),
])
def test_what_it_ran_is_said_from_where_the_two_part(told, others, said):
    assert oc.ran(_did(*told), _did(*others)) == said
    assert oc.ran({"ran": {"looked": ["git log -1"]}}, NOTHING) == "ran only `git log -1`"
    assert oc.ran({"ran": {"looked": ["git log -1", "git status"]}}, NOTHING) == "ran only `git log -1` and 1 more"
    assert oc.present(f"returned 5, and {said}") == f"returns 5, and {said.replace('ran', 'runs', 1)}"
    assert oc.present(said) == said.replace("ran", "runs", 1)


# ---------------------------------------------------------------- a check

BEFORE = '''import os
import shutil
import signal
import subprocess
import sys
import uuid
from pathlib import Path


def push(branch: str) -> bool:
    subprocess.run([sys.executable, "mark.py", "push", branch], check=True)
    return True


def release(version: str) -> str:
    os.system(f"git tag {version}")
    os.system("git push --tags")
    return version


def tell(name: str, text: str) -> None:
    subprocess.run(["mail", name], input=text, text=True)


def stop(pid: int) -> None:
    os.kill(pid, signal.SIGTERM)


def clean(folder: str, dry_run: bool = True) -> int:
    if not dry_run:
        subprocess.run(["docker", "volume", "rm", folder])
    return 1


def containers(name: str) -> list:
    out = subprocess.check_output(["docker", "ps", "-q", "--filter", name], text=True)
    return out.split()


def running(name: str) -> int:
    said = subprocess.run(["docker", "ps", "--quiet", "--filter", name], capture_output=True, text=True)
    return len(said.stdout.splitlines())


def networks(name: str) -> list:
    return subprocess.check_output(["docker", "network", "ls", "-q", "--filter", name], text=True).split()


def notify(text: str) -> str:
    done = subprocess.run(["notify-send", text])
    if done.returncode:
        print("nobody was told")
    return "sent"


def fetch(name: str) -> str:
    subprocess.run(["docker", "pull", name])
    return name


def restart(name: str) -> list:
    subprocess.run(["docker", "stop", name])
    return subprocess.check_output(["docker", "ps", "-q"], text=True).split()


def install(name: str) -> bool:
    subprocess.run(["pip", "install", name], check=True)
    return True


def has(name: str) -> bool:
    try:
        subprocess.run([name, "--check"])
    except FileNotFoundError:
        return False
    return True


def as_text(branch: str) -> int:
    return subprocess.run("git fetch origin main", shell=True).returncode


def by_python(name: str) -> int:
    return subprocess.run(["python3", "-m", "pip", "download", name]).returncode


def tidy(name: str) -> str:
    os.system("rm -rf build")
    return name


def made(name: str) -> int:
    subprocess.run(["convert", name, "b.jpg"])
    return os.path.getsize("b.jpg")


def stamped(name: str) -> str:
    subprocess.run(["docker", "tag", name, uuid.uuid4().hex])
    return name


def commit(message: str) -> bool:
    done = subprocess.run(["git", "commit", "--quiet", "-m", message])
    return done.returncode == 0
'''
CHANGES = {
    'subprocess.run([sys.executable, "mark.py", "push", branch], check=True)':
        'subprocess.run([sys.executable, "mark.py", "push", "--force", branch], check=True)',
    '    os.system("git push --tags")\n    return version': '    return version.strip()',
    'input=text, text=True': 'input=text.strip() + ".", text=True',
    'signal.SIGTERM': 'signal.SIGINT',
    'if not dry_run:': 'if dry_run:',
    'return out.split()': 'return [line for line in out.splitlines() if line]',
    '["docker", "ps", "--quiet", "--filter", name]': '["docker", "container", "ls", "--quiet", "--filter", name]',
    'subprocess.check_output(["docker", "network", "ls", "-q", "--filter", name], text=True).split()':
        'subprocess.run(["docker", "network", "ls", "--no-trunc", "-q", "--filter", name], capture_output=True, text=True).stdout.split()',
    '''    done = subprocess.run(["notify-send", text])
    if done.returncode:
        print("nobody was told")
''': '''    subprocess.run(["notify-send", text], check=True)
''',
    '["docker", "pull", name])': '["docker", "pull", name], check=True)',
    '["docker", "stop", name]': '["docker", "kill", name]',
    '["pip", "install", name], check=True)': '["pip", "install", name])',
    '''    try:
        subprocess.run([name, "--check"])
    except FileNotFoundError:
        return False
    return True''': '''    subprocess.run([name, "--check"])
    return True''',
    'subprocess.run("git fetch origin main", shell=True)': 'subprocess.run(["git", "fetch", "origin", "main"])',
    '["python3", "-m", "pip", "download", name]': '[sys.executable, "-m", "pip", "download", name]',
    'os.system("rm -rf build")': 'shutil.rmtree("build", ignore_errors=True)',
    'os.path.getsize("b.jpg")': 'Path("b.jpg").stat().st_size',
    'name, uuid.uuid4().hex': 'name, str(uuid.uuid4())',
    '["git", "commit", "--quiet", "-m", message]': '["git", "commit", "-m", message, "--quiet"]',
}
CHANGED = {  # function -> what it did before, and does now, on any of its inputs
    "push": ("ran `python mark.py push ", "ran `python mark.py push --force "),
    "release": ("ran `git tag ", "ran `git tag "),
    "tell": ("ran `mail ", "ran `mail "),
    "stop": ("ran `kill -", "ran `kill -"),
    "clean": ("ran no program", "ran `docker volume rm "),
    "restart": ("ran `docker stop ", "ran `docker kill "),
    "install": ("raised subprocess.CalledProcessError", "returned True"),
    "has": ("returned False", "raised FileNotFoundError"),
    "notify": ("returned 'sent'", "raised subprocess.CalledProcessError"),  # it coped with that one failing
    "networks": ("raised subprocess.CalledProcessError", "returned []"),  # asked another way, which proves nothing, but for this
}


@pytest.fixture(scope="module")
def checked(tmp_path_factory):
    """One check of a change to what a module's functions ask other programs for: (the project, the result)."""
    from conftest import git, write

    repo = tmp_path_factory.mktemp("commands") / "project"
    repo.mkdir()
    after = BEFORE
    for old, new in CHANGES.items():
        assert after.count(old) == 1, old
        after = after.replace(old, new)
    write(repo, {"app.py": BEFORE, "mark.py": MARK, ".gitignore": "__pycache__/\n"})
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "base")
    write(repo, {"app.py": after})
    return repo, check(Options(path=str(repo), python=sys.executable, examples=30, jobs=1, mutants=False, max_findings=20))


def test_a_changed_command_is_proven_and_the_same_one_given_another_way_isnt(checked):
    repo, result = checked
    found = {f.function.rpartition(".")[2]: f for f in result.findings}
    said = {name: (f.expected, f.actual) for name, f in found.items()}
    assert set(found) == set(CHANGED) and len(result.findings) == len(found), (said, result.notes, result.stopped)
    for name, (before, now) in CHANGED.items():
        assert said[name][0].startswith(before) and said[name][1].startswith(now), (name, said[name])
    assert not list(repo.rglob("it-ran"))


def test_the_finding_says_when_a_program_fails_or_isnt_there(checked):
    _, result = checked
    facts = {f.function.rpartition(".")[2]: dict(f.facts) for f in result.findings}
    assert facts["install"]["when"].startswith("`pip install ") and "` fails (made to happen" in facts["install"]["when"]
    assert facts["has"]["when"].startswith("`") and "` isn't installed (made to happen" in facts["has"]["when"]
    assert "none of these programs" in facts["push"]["programs"], facts["push"]


def test_a_check_the_change_adds_is_said_and_never_called_a_break(checked):
    # `run` for `check_output`, or check=True, where the old code went on whatever became of the program: no safety net was dropped
    _, result = checked
    assert ("app.fetch: it now checks whether `docker pull hello` fails, which the old code never did. Where it does, it raises "
            "subprocess.CalledProcessError (the old code returned 'hello')") in result.notes, result.notes
    assert not [note for note in result.notes if "now checks whether" in note and not note.startswith("app.fetch")], result.notes


def test_what_rests_on_an_answer_nobody_gave_is_said_to(checked):
    _, result = checked
    notes = "\n".join(result.notes)
    assert ("app.containers: each input llmproof tried needs an answer from the program docker, which llmproof doesn't start, "
            "so only the programs it asks for were compared") in notes, notes
    assert "app.made: each input llmproof tried needs an answer from the program convert" in notes, notes
    assert ("app.running: it reads what `docker container ls --quiet --filter hello` says, where it read what `docker ps --quiet --filter "
            "hello` says. llmproof starts neither, so it can't tell whether that changes what it does") in notes, notes


def test_a_proof_run_by_hand_starts_none_of_them_either(checked, tmp_path):
    repo, result = checked
    ran = _by_hand(repo, ".llmproof/findings")  # each fails on your code, as it says
    assert ran.returncode == 1 and f"{len(CHANGED)} failed" in ran.stdout and "passed" not in ran.stdout, ran.stdout[-3000:]
    old = tmp_path / "old"
    shutil.copytree(repo, old, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    (old / "app.py").write_text(BEFORE, encoding="utf-8")
    ran = _by_hand(old, ".llmproof/findings")  # and passes on the old
    assert ran.returncode == 0 and f"{len(CHANGED)} passed" in ran.stdout, ran.stdout[-3000:]
    assert not list(repo.rglob("it-ran")) and not list(old.rglob("it-ran"))
    source = {f.function.rpartition(".")[2]: f.test_source for f in result.findings}
    assert "(programs):" in source["push"] and "assert programs == ['python mark.py push " in source["push"], source["push"]
    assert "assert programs[:1] == ['docker stop " in source["restart"] and "suppress(" in source["restart"], source["restart"]
    assert "\nPROGRAMS = 1  # " in source["install"] and "\nPROGRAMS = None  # " in source["has"], source["install"]


def test_a_correct_change_to_code_that_only_looks_is_compared_by_what_it_finds(make_repo):
    old = ("import subprocess\n\n\ndef branch(short: bool) -> str:\n"
           "    return subprocess.check_output(['git', 'rev-parse', '--abbrev-ref', 'HEAD'], text=True).strip()\n\n\n"
           "def head(n: int) -> str:\n    return subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True)[:7]\n")
    new = (old.replace("['git', 'rev-parse', '--abbrev-ref', 'HEAD']", "['git', 'branch', '--show-current']")
           .replace("text=True)[:7]", "text=True)[:8]"))
    result = check(Options(path=str(make_repo({"app.py": old}, {"app.py": new})), python=sys.executable, examples=10, jobs=1, mutants=False))
    assert [f.function for f in result.findings] == ["app.head"], ([(f.call, f.expected, f.actual) for f in result.findings], result.notes)


# ---------------------------------------------------------------- your tests

def test_a_bug_in_a_command_that_no_test_of_yours_notices_is_shown_and_its_test_can_be_kept(make_repo):
    old = ("import subprocess\nimport sys\n\n\ndef push(branch: str, force: bool) -> int:\n"
           "    command = [sys.executable, 'mark.py', branch] + (['--force'] if force else [])\n    return subprocess.run(command).returncode\n")
    new = old.replace(" + (['--force'] if force else [])\n", "\n    if force:\n        command.append('--force')\n")
    tests = ("import subprocess\n\nimport app\n\n\ndef test_push(monkeypatch):\n    ran = []\n"
             "    monkeypatch.setattr(subprocess, 'run', lambda command: ran.append(command) or subprocess.CompletedProcess(command, 0))\n"
             "    assert app.push('main', False) == 0 and len(ran) == 1\n")
    repo = make_repo({"app.py": old, "mark.py": MARK, "test_app.py": tests}, {"app.py": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1))
    assert [f.kind for f in result.findings] == ["weak-tests"], ([(f.kind, f.call) for f in result.findings], result.notes)
    assert "--force'" in result.findings[0].test_source and "programs == [" in result.findings[0].test_source, result.findings[0].test_source
    assert not list(repo.rglob("it-ran"))
    kept = {path.name for path in keep(repo)}
    assert {"conftest.py", "llmproof_programs.py"} <= kept, kept
    shutil.rmtree(repo / ".llmproof")
    ran = _by_hand(repo, "tests/llmproof")
    assert ran.returncode == 0 and " passed" in ran.stdout and not list(repo.rglob("it-ran")), ran.stdout[-3000:]


def test_a_command_of_the_moment_is_no_test_to_keep(make_repo):
    # What git says of your project today is another thing tomorrow, and on another machine
    new = ("import subprocess\n\n\ndef label(n: int) -> str:\n"
           "    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True)\n    return head[:n] if n > 3 else 'none'\n")
    repo = make_repo({"app.py": "x = 1\n"}, {"app.py": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1))
    assert not result.findings, [(f.kind, f.call, f.test_source) for f in result.findings]


def test_your_own_tests_still_start_what_they_start(make_repo):
    # Only what llmproof calls itself starts nothing: a test of yours runs as it does for you
    source = "import subprocess\nimport sys\n\n\ndef say(text: str) -> str:\n    return {text}\n"
    said = "subprocess.check_output([sys.executable, 'say.py', text], text=True)"
    tests = "import app\n\n\ndef test_say():\n    assert app.say('hi') == 'hi'\n"
    repo = make_repo({"app.py": source.replace("{text}", said), "say.py": "import sys\n\nprint(sys.argv[1], end='')\n", "test_app.py": tests},
                     {"app.py": source.replace("{text}", f"{said}.upper()")})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1))
    assert [f.call for f in result.findings if f.kind == "breaks"] == ["test_app.py::test_say"], (
        [(f.kind, f.call, f.actual) for f in result.findings], result.notes)


def test_the_guard_goes_beside_the_proofs_only_when_one_asks_for_programs(make_repo):
    repo = make_repo({"app.py": "def f(n: int) -> int:\n    return n\n"}, {"app.py": "def f(n: int) -> int:\n    return n + 1\n"})
    result = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1, mutants=False))
    assert result.findings and not (repo / ".llmproof" / "findings" / "llmproof_programs.py").exists()
    assert subprocess.run([sys.executable, "-m", "pytest", "-q", ".llmproof/findings"], cwd=repo, capture_output=True).returncode == 1
