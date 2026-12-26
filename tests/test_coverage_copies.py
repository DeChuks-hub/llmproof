"""G4: coverage counts the harness and the pytest plugin where a check runs them: as copies in its workspace."""

from __future__ import annotations

from pathlib import Path

import pytest

coverage = pytest.importorskip("coverage")  # a dev dependency: the source archive's own run may lack it
from coverage import CoverageData  # noqa: E402

import coverage_copies  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
MODULES = ("_harness.py", "_plugin.py", "engine.py", "never_run.py")


def test_ci_gives_the_processes_the_tests_start_the_coverage_settings():
    # Found running CI's steps here on 4265330: with no --cov-config, pytest-cov tells the processes the tests start
    # to look for settings where they run, in a check's workspace, where there are none. They measured without
    # patch = ["_exit"], so a harness or pytest run that ends with os._exit lost what it measured.
    workflow = ROOT / ".github" / "workflows" / "ci.yml"
    if not workflow.exists():
        pytest.skip("the source archive has no workflows")
    assert "extra=(--cov --cov-config=pyproject.toml " in workflow.read_text(encoding="utf-8")


def test_what_each_of_cis_parts_measured_is_put_together_before_it_is_judged():
    # A part runs a quarter of the tests: judged by itself it would fail the floor, and left out it would be no measurement at all
    workflow = ROOT / ".github" / "workflows" / "ci.yml"
    if not workflow.exists():
        pytest.skip("the source archive has no workflows")
    text = workflow.read_text(encoding="utf-8")
    test, judged = text.split("\n  test:\n")[1].split("\n  coverage:\n")
    judged = judged.split("\n  lint:\n")[0]
    assert "coverage report" not in test and "python tests/coverage_copies.py" in test
    assert "name: coverage-${{ strategy.job-index }}" in test and "if-no-files-found: error" in test  # one name each: none replaces another
    assert "    needs: test\n" in judged and "pattern: coverage-*" in judged
    assert "coverage combine parts/*/coverage-data" in judged and "coverage report --skip-covered" in judged and "--fail-under=100" in judged


def test_two_parts_measurements_make_one_that_counts_a_line_either_ran(tmp_path):
    src = _src(tmp_path)
    for at, lines in enumerate(({str(src / "engine.py"): [1, 2]}, {str(src / "engine.py"): [2, 5], str(src / "_plugin.py"): [1]})):
        part = CoverageData(basename=str(tmp_path / f"part-{at}"))
        part.add_lines(lines)
        part.write()
        coverage_copies.main(str(tmp_path / f"part-{at}"), src)
    together = coverage.Coverage(data_file=str(tmp_path / "whole"), config_file=False)
    together.combine([str(tmp_path / "part-0"), str(tmp_path / "part-1")])
    data = together.get_data()
    assert sorted(data.lines(str(src / "engine.py"))) == [1, 2, 5] and sorted(data.lines(str(src / "_plugin.py"))) == [1]
    assert data.lines(str(src / "never_run.py")) == []  # and one that neither ran is still counted


def _measured(tmp_path, src):
    workspace = tmp_path / "llmproof-ab12cd" / "bin"
    other = tmp_path / "project" / "src" / "llmproof"  # a project a test checked, with an llmproof of its own
    data = CoverageData(basename=str(tmp_path / ".coverage"))
    data.add_lines({str(src / "engine.py"): [1, 2], str(src / "_harness.py"): [3],
                    str(workspace / "llmproof_harness.py"): [3, 4, 5], str(workspace / "llmproof_plugin.py"): [6],
                    str(other / "engine.py"): [7]})
    data.write()
    return data


def _src(tmp_path):
    src = tmp_path / "src" / "llmproof"
    src.mkdir(parents=True)
    for name in MODULES:
        (src / name).write_text("x = 1\n", encoding="utf-8")
    return src


def test_the_copies_a_check_ran_count_as_their_originals_and_nothing_else_does(tmp_path):
    src = _src(tmp_path)
    lines = coverage_copies.fold(_measured(tmp_path, src), src)
    assert lines == {str(src / "engine.py"): {1, 2}, str(src / "_harness.py"): {3, 4, 5},
                     str(src / "_plugin.py"): {6}, str(src / "never_run.py"): set()}  # a module nothing ran counts too


def test_the_data_file_is_rewritten_in_place_for_the_reports_after_it(tmp_path):
    src = _src(tmp_path)
    _measured(tmp_path, src)
    coverage_copies.main(str(tmp_path / ".coverage"), src)
    folded = CoverageData(basename=str(tmp_path / ".coverage"))
    folded.read()
    assert sorted(folded.measured_files()) == sorted(str(src / name) for name in MODULES)
    assert sorted(folded.lines(str(src / "_harness.py")) or ()) == [3, 4, 5]
