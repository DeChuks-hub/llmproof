"""End to end: llmproof on small git repositories, through the entry points users run."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from llmproof import cli, demo
from llmproof.engine import Options, check


def _snapshot(repo):
    return {p.relative_to(repo).as_posix(): p.read_bytes()
            for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts}


@pytest.fixture(scope="module")
def demo_run(tmp_path_factory):
    repo = demo.make_project(tmp_path_factory.mktemp("demo"))
    before = _snapshot(repo)
    result = check(Options(path=str(repo), python=sys.executable, examples=120))
    return repo, before, result


def test_llmproof_leaves_your_files_alone(demo_run):
    repo, before, _ = demo_run
    after = _snapshot(repo)
    assert {k: after[k] for k in before} == before  # nothing it did not write was changed
    assert all(k.startswith(".llmproof/findings/") for k in set(after) - set(before))  # not even a .pyc


def test_the_demo_finds_the_regression_the_crash_and_the_weak_tests(demo_run):
    _, _, result = demo_run
    found = {(f.kind, f.function.rsplit(".", 1)[1]) for f in result.findings}
    assert {("changed", "bulk_price"), ("changed", "apply_discount"), ("crash", "average_order")} <= found
    assert any(kind == "weak-tests" for kind, _ in found)
    bulk = next(f for f in result.findings if f.kind == "changed" and f.function.endswith("bulk_price"))
    assert bulk.call == "bulk_price(2.5, 10)"
    assert dict(bulk.facts)["before"] == "returned 22.5" and dict(bulk.facts)["now"] == "returned 25.0"


def test_every_finding_is_a_test_that_does_what_the_report_says(demo_run):
    repo, _, result = demo_run
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    for finding in result.findings:
        run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", finding.test_file],
                             cwd=str(repo), capture_output=True, text=True, env=env)
        must_fail = finding.kind in ("changed", "crash", "contract")
        assert run.returncode == (1 if must_fail else 0), (finding.test_file, run.stdout[-600:])


def test_a_refactor_that_keeps_behaviour_reports_nothing(make_repo):
    old = 'def greet(name: str, excited: bool = False) -> str:\n    end = "!" if excited else "."\n    return "Hello, " + name + end\n'
    new = 'def greet(name: str, excited: bool = False) -> str:\n    return f"Hello, {name}{\'!\' if excited else \'.\'}"\n'
    repo = make_repo({"greet.py": old}, {"greet.py": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=80, mutants=False))
    assert result.verdict == "clean" and result.stats.inputs > 0
    assert not (repo / ".llmproof").exists()


def test_the_cli_prints_json_and_exits_1_when_it_has_proof(make_repo, capsys):
    repo = make_repo({"fees.py": "def fee(amount: int) -> int:\n    return amount // 10\n"},
                     {"fees.py": "def fee(amount: int) -> int:\n    return amount // 10 + 1\n"})
    code = cli.main(["check", str(repo), "--json", "--no-mutants", "--examples", "40", "--python", sys.executable])
    data = json.loads(capsys.readouterr().out)
    assert code == 1 and data["verdict"] == "proof"
    finding = data["findings"][0]
    assert finding["kind"] == "changed" and finding["call"] == "fee(3)"
    assert finding["command"] == f"python -m pytest {finding['test_file']}"
    assert (repo / finding["test_file"]).is_file()


def test_outside_a_git_repository_the_check_stops_with_exit_code_2(tmp_path, capsys):
    assert cli.main(["check", str(tmp_path)]) == 2
    assert "not inside a git repository" in capsys.readouterr().out
