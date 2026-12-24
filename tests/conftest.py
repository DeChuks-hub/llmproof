"""Shared helpers: small throwaway git repositories to run llmproof on."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

# Small projects that tests/test_false_alarms.py runs llmproof on: their own tests are not llmproof's.
collect_ignore = ["false_alarms"]


def pytest_addoption(parser):
    parser.addoption("--part", metavar="K/N", help="run one part of the tests in N, as CI does where they take longest, each on a machine "
                                                   "of its own")


def part_of(tests: list, part: str) -> list:
    """Part K of the tests in N: every Nth, so that each part has some of every file, and takes about as long as the others."""
    at, _, count = part.partition("/")
    if not (at.isdigit() and count.isdigit() and 1 <= int(at) <= int(count)):
        raise pytest.UsageError(f"--part takes one part of so many, such as 1/3, and not {part!r}")
    return tests[int(at) - 1::int(count)]


def pytest_collection_modifyitems(config, items):
    part = config.getoption("--part")
    if part is not None:
        mine = part_of(items, part)
        config.hook.pytest_deselected(items=[item for item in items if item not in mine])
        items[:] = mine


@pytest.fixture(autouse=True, scope="session")
def _no_ci_event():
    """In GitHub Actions the pull request being tested would be read as intent; tests set their own.

    Session-wide, so it also covers the fixtures a whole module shares: on a Dependabot pull request,
    the version numbers in its text once changed the inputs the demo test expects.
    """
    patch = pytest.MonkeyPatch()
    patch.delenv("GITHUB_EVENT_PATH", raising=False)
    yield
    patch.undo()


@pytest.fixture(autouse=True, scope="session")
def _no_line_listener_at_exit():
    """The harness's line recorder, which tests that run the harness in this process start, is given back at the end
    (LineTrace.release): left on, its callback ran while Python shut down, after the harness's globals were gone, and
    wrote "Exception ignored in" with a traceback below the results."""
    yield
    from llmproof import _harness

    _harness.LineTrace.release()


@pytest.fixture(autouse=True, scope="session")
def _time_to_make_inputs_simpler():
    """The call a test expects a finding to be shown on is the one a machine with time to spare ends at, however busy this one is."""
    from llmproof import engine

    patch = pytest.MonkeyPatch()
    patch.setattr(engine, "SHRINK_FOR", 300.0)
    yield
    patch.undo()


@pytest.fixture(autouse=True, scope="session")
def _own_temporary_folder(tmp_path_factory):
    """The tests' temporary files (llmproof's workspaces, nested runs') go to a folder of the session's, never
    the machine's, and no test may leave a workspace there: one test once left one behind on every run."""
    # A socket's path has 103 characters at most on macOS, whose own temporary folder has 49 and pytest's in it 89
    folder = Path(tempfile.mkdtemp(prefix="tests-", dir="/tmp")) if sys.platform == "darwin" else tmp_path_factory.mktemp("temp")
    patch = pytest.MonkeyPatch()
    for name in ("TEMP", "TMP", "TMPDIR"):
        patch.setenv(name, str(folder))
    patch.setattr(tempfile, "tempdir", str(folder))
    yield folder
    patch.undo()
    left = sorted(p.name for p in folder.iterdir() if p.name.startswith("llmproof-"))
    if sys.platform == "darwin":
        shutil.rmtree(folder, ignore_errors=True)
    assert not left, f"tests left llmproof's folders behind: {left}"


@pytest.fixture
def linked_temp(tmp_path, monkeypatch):
    """A temporary folder that is reached through a link, as macOS's own is (/var leads to /private/var)."""
    held, link = tmp_path / "held", tmp_path / "temp"
    held.mkdir()
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(held), str(link))
    else:
        link.symlink_to(held, target_is_directory=True)
    for name in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(name, str(link))
    monkeypatch.setattr(tempfile, "tempdir", str(link))
    yield link
    link.rmdir() if sys.platform == "win32" else link.unlink()  # the link alone


@pytest.fixture
def network_block(monkeypatch):
    """The harness's block_network, for a test to switch on: everything it replaces is put back after the test."""
    from llmproof import _harness

    replaced = [(socket.socket, name) for name in ("connect", "connect_ex", "send", "sendall", "sendto", "sendmsg")]
    replaced += [(socket, name) for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr")]
    if sys.platform == "win32":
        from asyncio.windows_events import IocpProactor

        replaced += [(IocpProactor, name) for name in ("connect", "send", "sendto")]
    for owner, name in replaced:
        if hasattr(owner, name):
            monkeypatch.setattr(owner, name, getattr(owner, name))
    return _harness.block_network


@pytest.fixture
def js_packages():
    """js_packages(repo, name, ...): real npm packages, installed in a project as links to those of tests/js (npm ci --ignore-scripts
    there; LLMPROOF_TEST_PACKAGES names another folder, or "require", which makes a missing one an error)."""
    told = os.environ.get("LLMPROOF_TEST_PACKAGES", "")
    packages = (Path(__file__).with_name("js") if told in ("", "require") else Path(told)) / "node_modules"
    links: list[Path] = []

    def install(repo: Path, *names: str) -> None:
        for name in names:
            if not (packages / name / "package.json").is_file():
                assert told != "require", f"{name} is not in {packages}"
                pytest.skip(f"needs {name}: npm ci --ignore-scripts, in tests/js")
            link = repo / "node_modules" / name
            link.parent.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32":
                import _winapi
                _winapi.CreateJunction(str(packages / name), str(link))
            else:
                link.symlink_to(packages / name, target_is_directory=True)
            links.append(link)

    yield install
    for link in links:  # the link alone: nothing may follow it into the packages
        link.rmdir() if sys.platform == "win32" else link.unlink()


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-c", "user.name=llmproof tests", "-c", "user.email=tests@example.invalid",
                           "-c", "commit.gpgsign=false", *args], cwd=str(repo), check=True, capture_output=True,
                          text=True)
    return proc.stdout


def write(repo: Path, files: dict) -> None:
    """Write each file; one whose text is None is deleted."""
    for rel, text in files.items():
        path = repo / rel
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.fixture
def make_repo(tmp_path):
    """make_repo(base_files, changed_files) -> a repo with one commit and the changes left uncommitted."""

    def make(files: dict, changes: dict | None = None, name: str = "repo") -> Path:
        repo = tmp_path / name
        repo.mkdir()
        write(repo, files)
        git(repo, "init", "-q")
        git(repo, "add", ".")
        git(repo, "commit", "-q", "-m", "base")
        write(repo, changes or {})
        return repo

    return make
