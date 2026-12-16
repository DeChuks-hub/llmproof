"""The SWE-bench runner's summary, the text its job page shows. Nothing here runs a task."""

from __future__ import annotations

import json
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture
def swebench(monkeypatch):
    if not (ROOT / "benchmarks" / "swebench.py").exists():
        pytest.skip("the source archive has no benchmarks")
    monkeypatch.syspath_prepend(str(ROOT / "benchmarks"))
    import swebench
    return swebench


def _task(folder, task: str, wrong: dict, fix: dict) -> None:
    path = folder / task / "result.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"task": task, "why": "it reads the wrong field",
                                "cases": {"wrong": {"llmproof": wrong}, "fix": {"llmproof": fix}}}), encoding="utf-8")


def test_the_summary_reports_the_issues_examples_apart_from_the_counts(swebench, tmp_path):
    flagged = {"flagged": True, "findings": [{"kind": "changed"}, {"kind": "breaks"}], "seconds": 20,
               "examples": {"state": "ran", "leaves_it": True}}
    quiet = {"flagged": False, "findings": [], "seconds": 10, "examples": {"state": "ran", "confirmed": True}}
    _task(tmp_path / "run", "a", flagged, quiet)
    _task(tmp_path / "run", "b", dict(quiet, examples={}), dict(quiet, examples={"state": "none"}))
    lines = swebench.summary(tmp_path / "run").splitlines()
    assert lines[0] == "2 wrong patches, each with its accepted fix; 2 ran both."
    assert lines[4:7] == ["| llmproof | 1 of 2 | 0 of 2 | 10 s | 0 |", "",
                          "Task examples (reported, never counted): the issue shows an example llmproof ran on 1 of 2 "
                          "tasks. Left as it was: 1 wrong patch, 0 accepted fixes. Gives what the issue shows: "
                          "1 accepted fix, 0 wrong patches."]
    assert lines[-2:] == ["| a | it reads the wrong field | proof (breaks, changed) / - |",
                          "| b | it reads the wrong field | - / - |"]
    _task(tmp_path / "plain", "a", dict(flagged, examples={}), dict(quiet, examples={}))  # a run without the option
    assert "Task examples" not in swebench.summary(tmp_path / "plain")
    assert swebench._examples_summary([]) == []
