"""The SWE-bench runner's summary, the text its job page shows. Nothing here runs a task."""

from __future__ import annotations

import io
import json
import pathlib
import urllib.error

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
    where = {"label": "found in", "text": "t.py, file 2 of the 25 other test files llmproof ran (see --related-tests)"}
    flagged = {"flagged": True, "findings": [{"kind": "changed", "function": "m.f"},
                                             {"kind": "breaks", "function": "m|g`x", "input": "t.py::test_g", "facts": [where]}],
               "seconds": 20, "examples": {"state": "ran", "leaves_it": True}, "verdict": "held",
               "stats": {"functions": 2, "inputs": 50, "unreached": 3, "captured": 2, "searched": 1, "related": 25,
                         "phases": {"baseline": 3.0, "related tests": 41.6},
                         "unwritten": {"Node": 1, "Quantity": 3, "a|b": 1, "C": 1, "D": 1},
                         "search_goals": 4, "search_tries": 120, "search_skipped": 1}, "notes": ["one", "a | b"]}
    quiet = {"flagged": False, "findings": [], "seconds": 10, "examples": {"state": "ran", "confirmed": True},
             "intended": [{"function": "m.h", "call": "h(1)", "matched": "h`"}]}
    _task(tmp_path / "run", "a", flagged, quiet)
    _task(tmp_path / "run", "b", dict(quiet, examples={}), dict(quiet, examples={"state": "none"}))
    text = swebench.summary(tmp_path / "run")
    lines = text.split("\n\n<details>")[0].splitlines()
    assert lines[0] == "2 wrong patches, each with its accepted fix; 2 ran both."
    assert lines[4:9] == ["| llmproof | 1 of 2 | 0 of 2 | 10 s | 0 |", "",
                          "llmproof's flags by what they prove: a behaviour change on 1 wrong patches and 0 accepted "
                          "fixes; only gaps in the project's own tests (untested, weak-tests) on 0 wrong patches and 0 "
                          "accepted fixes.", "",
                          "Task examples (reported, never counted): the issue shows an example llmproof ran on 1 of 2 "
                          "tasks. Left as it was: 1 wrong patch, 0 accepted fixes. Gives what the issue shows: "
                          "1 accepted fix, 0 wrong patches."]
    assert lines[-2:] == ["| a | it reads the wrong field | proof (breaks, changed) / - |",
                          "| b | it reads the wrong field | - / - |"]
    # each case's findings and first notes, folded under the table, with the text made safe for Markdown
    assert ("- **a** (wrong): held, 2 functions, 50 inputs, 3 changed lines no input ran, 2 inputs from its tests' "
            "calls, 25 other test files run in 42 s, tests' calls not written down, by argument type: Quantity 3, C 1, "
            "D 1, Node 1, search reached 1 of 4 in 120 tries, search not run in 1 functions; found changed `m.f`; "
            "breaks `m/g'x` (`t.py::test_g`, file 2 of 25); notes `one`; `a / b`") in text
    assert "- **a** (fix): stopped, 0 functions, 0 inputs; asked for, not counted: `h(1)` (the intent names `h'`)" in text
    assert text.rstrip().endswith("</details>")
    _task(tmp_path / "plain", "a", dict(flagged, examples={}), dict(quiet, examples={}))  # a run without the option
    assert "Task examples" not in swebench.summary(tmp_path / "plain")
    assert swebench._examples_summary([]) == []


def test_a_test_a_change_breaks_keeps_the_place_it_was_found_in_the_cases_result(swebench):
    # run 50823457562 named the tests xarray-7393's wrong patch breaks among its other test files, without the place
    # of each one's file: a case's result kept each finding's kind, function and input, and none of its facts
    where = {"label": "found in", "text": "t.py, file 2 of the 8 other test files llmproof ran (see --related-tests)"}
    report = {"verdict": "proven", "notes": [str(n) for n in range(10)],
              "findings": [{"kind": "breaks", "function": "m.f", "input": "t.py::test_g", "line": 3,
                            "facts": [{"label": "your test", "text": "t.py::test_g"}, where, "odd"]},
                           {"kind": "changed", "function": "m.f", "input": "f(1)", "facts": [{"label": "input"}]}],
              "intended": [{"function": "m.h", "call": f"h({n})", "extra": 1} for n in range(12)]}
    kept = swebench._kept(report)
    assert kept["findings"] == [{"kind": "breaks", "function": "m.f", "input": "t.py::test_g", "expected": None,
                                 "actual": None, "facts": [where]},
                                {"kind": "changed", "function": "m.f", "input": "f(1)", "expected": None,
                                 "actual": None, "facts": []}]
    assert swebench._found(kept["findings"][0]) == "breaks `m.f` (`t.py::test_g`, file 2 of 8)"
    assert kept["verdict"] == "proven" and kept["flagged"] is True and len(kept["notes"]) == 8
    assert len(kept["intended"]) == 10 and "extra" not in kept["intended"][0]
    assert swebench._kept({})["flagged"] is False


def _docker(calls: list, answers: list):
    """A stand-in for subprocess.run that records each docker command and the DOCKER_CONFIG it ran with."""
    import subprocess

    def run(cmd, **kwargs):
        calls.append((cmd, (kwargs.get("env") or {}).get("DOCKER_CONFIG")))
        code, err = answers.pop(0)
        return subprocess.CompletedProcess(cmd, code, stdout="[]" if cmd[1] == "info" else "", stderr=err)
    return run


def test_each_wrong_patchs_failing_tests_are_listed_with_whether_the_check_runs_their_file(swebench, tmp_path, capsys):
    results = tmp_path / "patchdiff" / "PatchDiff" / "results"
    results.mkdir(parents=True)
    fails = {"oracle_pass_model_fail": ["pkg/tests/test_a.py::test_kept", "pkg/tests/test_b.py::test_elsewhere"],
             "difference": "functionality"}
    for tool in swebench.TOOL_NAMES:
        runall = {"o__p-1": fails} if tool == "CodeStory" else {}
        (results / f"RQ1_{tool}_runall.json").write_text(json.dumps(runall), encoding="utf-8")
    (results / "RQ34.csv").write_text("tool,instance,pattern,correctness\n", encoding="utf-8")
    test_patch = "--- a/pkg/tests/test_a.py\n+++ b/pkg/tests/test_a.py\n@@ -1 +1,2 @@\n+x\n"
    (tmp_path / "verified.json").write_text(json.dumps([{
        "instance_id": "o__p-1", "repo": "o/p", "base_commit": "abc", "version": "1", "patch": "fix",
        "test_patch": test_patch, "problem_statement": "the issue"}]), encoding="utf-8")
    (tmp_path / "preds").mkdir()
    for name in swebench.TOOL_NAMES.values():
        pred = {"instance_id": "o__p-1", "model_patch": "diff --git a/pkg/m.py b/pkg/m.py\n"}
        (tmp_path / "preds" / f"{name}.jsonl").write_text(json.dumps(pred) if name == swebench.TOOL_NAMES["CodeStory"]
                                                           else "", encoding="utf-8")
    swebench.failing(tmp_path)
    out = capsys.readouterr().out
    assert "CodeStory/o__p-1: fails 2, 1 in the fix's test files ['pkg/tests/test_a.py']" in out
    assert "    in  pkg/tests/test_a.py::test_kept" in out and "    out pkg/tests/test_b.py::test_elsewhere" in out


def test_a_pull_the_registry_refuses_is_tried_again_with_no_stored_login(swebench, monkeypatch):
    calls: list = []
    refused = "Error response from daemon: authentication required - incorrect username or password"
    monkeypatch.setattr(swebench.subprocess, "run", _docker(calls, [(1, refused), (0, "")]))
    monkeypatch.setattr(swebench.time, "sleep", lambda seconds: None)
    assert swebench._pull("swebench/sweb.eval.x86_64.a:latest").returncode == 0
    (first, login), (second, empty) = calls
    assert first == second == ["docker", "pull", "-q", "swebench/sweb.eval.x86_64.a:latest"]
    assert login is None and empty and not pathlib.Path(empty).exists()  # an empty config, gone afterwards


def test_a_pull_that_fails_twice_says_both_reasons_and_the_mirrors(swebench, monkeypatch):
    calls: list = []
    monkeypatch.setattr(swebench.subprocess, "run", _docker(calls, [(1, "failed to resolve ref"), (1, "denied"),
                                                                    (0, "")]))
    monkeypatch.setattr(swebench.time, "sleep", lambda seconds: None)
    pulled = swebench._pull("swebench/sweb.eval.x86_64.a:latest")
    assert pulled.returncode == 1
    assert pulled.stderr == "failed to resolve ref | with no login: denied | mirrors: []"
    assert calls[-1][0][:2] == ["docker", "info"]


class _Answers:
    """urlopen's stand-in: each call gives the next answer, an error to raise or a body to read."""

    def __init__(self, answers):
        self.answers, self.urls = list(answers), []

    def __call__(self, url, timeout):
        self.urls.append(url)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(answer)


def test_a_download_a_server_fails_is_tried_again_and_a_missing_file_is_not(swebench, monkeypatch, tmp_path):
    def refused(code):
        return urllib.error.HTTPError("https://zenodo.org/f?download=1", code, "no", {}, None)

    waits: list = []
    monkeypatch.setattr(swebench.time, "sleep", waits.append)
    answers = _Answers([refused(504), ConnectionResetError("reset"), b"the archive"])
    monkeypatch.setattr(swebench.urllib.request, "urlopen", answers)
    assert swebench._get("https://zenodo.org/f?download=1", tmp_path / "a" / "f.7z").read_bytes() == b"the archive"
    assert waits == [30, 120] and len(answers.urls) == 3  # a 504, then a reset, then the file

    waits.clear()
    monkeypatch.setattr(swebench.urllib.request, "urlopen", _Answers([refused(429), b'{"rows": []}']))
    assert swebench._get_json("https://datasets-server.huggingface.co/rows") == {"rows": []}
    assert waits == [30]  # too many requests: worth another try

    waits.clear()
    monkeypatch.setattr(swebench.urllib.request, "urlopen", _Answers([refused(404)]))
    with pytest.raises(urllib.error.HTTPError):
        swebench._get("https://zenodo.org/f?download=1", tmp_path / "b.7z")
    assert waits == []  # a missing file stays missing

    monkeypatch.setattr(swebench.urllib.request, "urlopen", _Answers([refused(503)] * 3))
    with pytest.raises(urllib.error.HTTPError):  # three tries, then the error
        swebench._get("https://zenodo.org/f?download=1", tmp_path / "c.7z")
    assert waits == [30, 120]


def test_a_pull_that_works_is_not_repeated(swebench, monkeypatch):
    calls: list = []
    monkeypatch.setattr(swebench.subprocess, "run", _docker(calls, [(0, "")]))
    assert swebench._pull("swebench/sweb.eval.x86_64.a:latest").returncode == 0
    assert len(calls) == 1
