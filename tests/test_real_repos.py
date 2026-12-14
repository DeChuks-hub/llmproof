"""The real-repository runner: its list, its install guesses, and its summary. Nothing here runs a repository."""

from __future__ import annotations

import json
import pathlib
import sys
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture
def realrepos(monkeypatch):
    if not (ROOT / "benchmarks" / "realrepos.py").exists():
        pytest.skip("the source archive has no benchmarks")
    monkeypatch.syspath_prepend(str(ROOT / "benchmarks"))
    import realrepos
    return realrepos


def test_the_list_is_four_batches_of_five_repositories_at_pinned_commits(realrepos):
    repos = realrepos.load()
    first = [r for r in repos if r.get("set") != "gallery"]  # batches 5 and up: the proof gallery's repositories
    assert len({r["repo"] for r in repos}) == len(repos) and len(first) == 20
    assert [len(realrepos.matrix(batch)) for batch in (1, 2, 3, 4)] == [5, 5, 5, 5]
    assert all(r["batch"] >= 5 for r in repos if r.get("set") == "gallery")
    assert all(set(row) == {"id", "repo", "python"} for row in realrepos.matrix(1))


def test_a_few_repositories_can_be_picked_from_any_batch(realrepos):
    ids = [r["id"] for r in realrepos.load()]
    assert [row["id"] for row in realrepos.matrix(1, f"{ids[-1]}, {ids[0]}")] == [ids[0], ids[-1]]
    with pytest.raises(ValueError):
        realrepos.matrix(1, "no-such-repository")


def test_setup_stops_installing_when_its_time_is_up(realrepos, tmp_path, monkeypatch):
    # Found on a real repository: a dependency build that hung once used the job's whole 30 minutes.
    calls = []
    monkeypatch.setattr(realrepos, "_step", lambda record, label, cmd, timeout, cwd=None: calls.append(label) or True)
    record = {"setup": []}
    realrepos._install(record, tmp_path, tmp_path / "venv", "python", [], deadline=time.monotonic() + 10)
    assert calls == [] and [s["run"] for s in record["setup"]] == ["out of time"]


def test_installs_from_an_attempt_that_was_not_kept_are_not_counted(realrepos):
    record = {"id": "a", "outcome": "held", "setup": [{"run": "(not kept) pip install --editable .", "ok": False},
                                                      {"run": "pip install --editable .", "ok": True}]}
    assert realrepos.row(record)["installs_failed"] == []


@pytest.mark.parametrize("key, bad", [("repo", "a/b; curl x"), ("commit", "main"), ("id", "$(id)"),
                                      ("python", "3.12 && x"), ("batch", "1")])
def test_an_entry_a_workflow_should_not_see_is_refused(realrepos, tmp_path, key, bad):
    entry = {"id": "x", "repo": "a/b", "commit": "0" * 40, "python": "3.12", "batch": 1}
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps({"repos": [dict(entry, **{key: bad})]}), encoding="utf-8")
    with pytest.raises(ValueError):
        realrepos.load(cases)


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib is new in Python 3.11")
def test_the_install_plan_finds_test_extras_groups_and_requirement_files(realrepos, tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "p"\ndependencies = ["requests"]\n'
        '[project.optional-dependencies]\ntest = ["pytest"]\ndocs = ["sphinx"]\n'
        '[dependency-groups]\ndev = ["pytest-cov"]\n'
        '[tool.poetry.group.dev.dependencies]\npython = "^3.9"\npytest-mock = "^3.0"\n', encoding="utf-8")
    (tmp_path / "requirements-dev.txt").write_text("hypothesis\n", encoding="utf-8")
    assert realrepos.install_plan(tmp_path) == [
        ["--editable", ".[test]"], ["--group", "dev"], ["pytest-mock"],
        ["--requirement", "requirements-dev.txt"], ["pytest"]]


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib is new in Python 3.11")
def test_an_extra_named_after_a_changed_folder_is_installed_too(realrepos, tmp_path):
    # Found on a real repository: the changed module needed sqlalchemy, from the project's "fleet" extra.
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "p"\n[project.optional-dependencies]\ndev = ["pytest"]\nfleet = ["sqlalchemy"]\n'
        'docs = ["sphinx"]\n', encoding="utf-8")
    plan = realrepos.install_plan(tmp_path, ["src/fleet/fleet_tools.py", "docs.md"])
    assert plan[0] == ["--editable", ".[dev,fleet]"]


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib is new in Python 3.11")
def test_a_project_kept_in_a_subfolder_and_pixi_test_tools_are_installed(realrepos, tmp_path):
    # Found on real repositories: the code lived in claude-tooling/ with its own requirements, and pytest-cov
    # came from a pixi feature, so pytest refused --cov.
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "p"\n[tool.pixi.feature.tests.pypi-dependencies]\npytest-cov = "*"\n'
        'p = { path = ".", editable = true }\n', encoding="utf-8")
    (tmp_path / "claude-tooling").mkdir()
    (tmp_path / "claude-tooling" / "requirements.txt").write_text("fastapi\n", encoding="utf-8")
    plan = realrepos.install_plan(tmp_path, ["claude-tooling/app/api/routes/chat.py"])
    assert plan == [["--editable", "."], ["pytest-cov"], ["--requirement", "claude-tooling/requirements.txt"],
                    ["pytest"]]


def test_a_setup_py_project_asks_for_the_usual_test_extras(realrepos, tmp_path):
    (tmp_path / "setup.py").write_text("", encoding="utf-8")
    assert realrepos.install_plan(tmp_path) == [["--editable", ".[test,tests,testing]"], ["pytest"]]


def test_the_summary_reads_what_the_checks_hand_back_as_data(realrepos):
    proven = {"id": "a", "repo": "o/r", "commit": "1" * 40, "tool": "claude", "outcome": "proven", "seconds": 61.0,
              "setup": [{"run": "pip install --editable .", "ok": True}],
              "result": {"verdict": "proven", "notes": ["<img src=x onerror=alert(1)> | @someone"],
                         "stats": {"functions": 2, "inputs": 300, "mutants": 10, "killed": 8},
                         "findings": [{"kind": "changed", "function": "m.f", "input": "f(1)", "suspect": {"line": 3}}]}}
    broken = {"id": "b", "repo": "o/s", "outcome": "setup failed",
              "setup": [{"run": "git clone", "ok": False, "tail": "fatal: not found"}]}
    garbled = {"id": 5, "result": {"findings": "not a list", "stats": [], "notes": [1, 2]}, "seconds": "soon"}
    rows = [realrepos.row(r) for r in (proven, broken, garbled)]
    text = realrepos.summary(rows)
    assert "3 repositories: 1 no result, 1 proven, 1 setup failed. Findings: 1 changed." in text
    assert "<img" not in text and "&lt;img" in text and "\\|" in text and "@someone" not in text
    assert rows[0]["findings"] == [{"kind": "changed", "function": "m.f", "input": "f(1)", "expected": "",
                                    "actual": "", "line": "3"}]
    assert rows[0]["stats"] == {"functions": 2, "inputs": 300, "mutants": 10, "killed": 8}
    assert rows[1]["detail"] == "fatal: not found" and rows[1]["installs_failed"] == ["git clone"]
    assert rows[2]["seconds"] is None and rows[2]["findings"] == []


def test_the_gallery_shows_each_test_and_nothing_can_break_out_of_its_code(realrepos):
    source = 'def test_f():\n    assert f("```") == 1\n'
    found = {"repo": "o/r", "commit": "1" * 40, "tool": "claude", "title": "Fix `f`", "seconds": 9.5,
             "result": {"findings": [{"title": "Your tests miss a bug", "function": "m.f`x", "input": "f('a')",
                                      "expected": "1", "actual": "2", "checked": "fails twice",
                                      "test": {"command": "python -m pytest t.py", "source": source}}]}}
    forged = {"repo": "o/r](https://evil.example)", "commit": "1" * 40, "result": found["result"]}
    text = realrepos.gallery([found, forged, {"result": "not a table"}])
    assert [line for line in text.splitlines() if line.startswith("## ")] == ["## o/r"] and "evil" not in text
    assert "[111111111](https://github.com/o/r/commit/" + "1" * 40 + ")" in text
    assert "````python\n" + source + "````" in text  # a fence longer than the backticks inside
    assert "`m.f'x`" in text and "- Expected `1`; got `2`" in text and "- Run: `python -m pytest t.py`" in text
    gap = dict(found, result={"findings": [{"kind": "untested", "title": "No test covers this change", "function": "m.g",
                                            "input": "g(0)", "expected": "returned 0", "actual": "returned 1"}]})
    assert "- Your code: `returned 0`; with the planted bug `returned 1`" in realrepos.gallery([gap])
    assert realrepos.gallery([]) == "No findings.\n"
