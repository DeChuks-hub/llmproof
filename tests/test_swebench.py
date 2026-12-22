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


def _task(folder, task: str, wrong: dict, fix: dict, **extra) -> None:
    path = folder / task / "result.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"task": task, "why": "it reads the wrong field", **extra,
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


def _published(swebench, folder, wrong: dict) -> None:
    """PatchDiff's results and SWE-bench Verified, as fetch leaves them in ``folder``. ``wrong`` maps each (tool,
    instance) to the developer tests its patch fails that the fix passes; each instance is a project of its own, and
    its fix's tests change pkg/tests/test_a.py."""
    results = folder / "patchdiff" / "PatchDiff" / "results"
    results.mkdir(parents=True)
    for tool in swebench.TOOL_NAMES:
        runall = {instance: {"oracle_pass_model_fail": tests, "difference": "functionality"}
                  for (named, instance), tests in wrong.items() if named == tool}
        (results / f"RQ1_{tool}_runall.json").write_text(json.dumps(runall), encoding="utf-8")
    (results / "RQ34.csv").write_text("tool,instance,pattern,correctness\n", encoding="utf-8")
    test_patch = "--- a/pkg/tests/test_a.py\n+++ b/pkg/tests/test_a.py\n@@ -1 +1,2 @@\n+x\n"
    (folder / "verified.json").write_text(json.dumps([{
        "instance_id": instance, "repo": instance.split("-")[0].replace("__", "/"), "base_commit": "abc",
        "version": "1", "patch": "fix", "test_patch": test_patch, "problem_statement": "the issue"}
        for instance in sorted({instance for _, instance in wrong})]), encoding="utf-8")
    (folder / "preds").mkdir()
    for tool, name in swebench.TOOL_NAMES.items():
        preds = [{"instance_id": instance, "model_patch": "diff --git a/pkg/m.py b/pkg/m.py\n"}
                 for named, instance in wrong if named == tool]
        (folder / "preds" / f"{name}.jsonl").write_text("\n".join(json.dumps(p) for p in preds), encoding="utf-8")


def test_each_wrong_patchs_failing_tests_are_listed_with_whether_the_check_runs_their_file(swebench, tmp_path, capsys):
    _published(swebench, tmp_path, {("CodeStory", "o__p-1"): ["pkg/tests/test_a.py::test_kept",
                                                              "pkg/tests/test_b.py::test_elsewhere"]})
    swebench.failing(tmp_path)
    out = capsys.readouterr().out
    assert "CodeStory/o__p-1: fails 2, 1 in the fix's test files ['pkg/tests/test_a.py']" in out
    assert "    in  pkg/tests/test_a.py::test_kept" in out and "    out pkg/tests/test_b.py::test_elsewhere" in out


def test_a_chosen_patch_carries_the_developer_tests_it_fails_and_a_run_can_name_its_cases(swebench, tmp_path, capsys,
                                                                                         monkeypatch):
    # 22 December: to see why llmproof missed 15 of 27 wrong patches, a run of just those, each case's result naming
    # the developer tests its patch fails, so the summary can say where llmproof looked for each
    tests = [f"pkg/tests/test_{n}.py::test_x" for n in range(10)]
    _published(swebench, tmp_path, {("CodeStory", "o__p-1"): tests, ("OpenHands", "q__r-2"): tests[:1]})
    chosen = swebench.select(tmp_path, 30)
    assert [t["id"] for t in chosen] == ["CodeStory/o__p-1", "OpenHands/q__r-2"]
    assert chosen[0]["developer"] == tests[:8] and chosen[1]["developer"] == tests[:1]  # at most 8 a case
    assert [t["id"] for t in swebench.select(tmp_path, 30, only={"OpenHands/q__r-2"})] == ["OpenHands/q__r-2"]
    swebench.main(["select", str(tmp_path), "--count", "30", "--only", " OpenHands/q__r-2,nobody/x"])
    assert [t["id"] for t in json.loads(capsys.readouterr().out)] == ["OpenHands/q__r-2"]
    swebench.main(["select", str(tmp_path), "--count", "1", "--only", ""])  # no case named: the first ``count``
    assert [t["id"] for t in json.loads(capsys.readouterr().out)] == ["CodeStory/o__p-1"]
    # a case whose image can't be pulled still says which developer tests it fails, and which test files it was given
    import subprocess
    monkeypatch.setattr(swebench, "_pull", lambda image: subprocess.CompletedProcess([], 1, "", "no such image"))
    (tmp_path / "pilot.json").write_text(json.dumps(chosen), encoding="utf-8")
    swebench.check(0, tmp_path / "pilot.json", tmp_path, tmp_path / "out")
    capsys.readouterr()
    result = json.loads((tmp_path / "out" / "result.json").read_text(encoding="utf-8"))
    assert result["stopped"].startswith("no image") and result["developer"] == tests[:8]
    assert result["tests"] == ["pkg/tests/test_a.py"]


def test_the_summary_places_each_developer_test_a_wrong_patch_fails_where_llmproof_looked(swebench, tmp_path):
    stats = {"related": 2, "related_files": ["pkg/tests/test_c.py", "pkg/tests/test_d.py"],
             "related_unrun": ["pkg/tests/test_e.py"]}
    broke = {"kind": "breaks", "function": "m.f", "input": "pkg/tests/test_d.py::test_y[a|b]", "facts": []}
    wrong = {"flagged": True, "findings": [broke], "stats": stats, "verdict": "proven"}
    fix = {"flagged": False, "findings": [], "stats": {}, "verdict": "held"}
    developer = ["pkg/tests/test_a.py::test_given", "pkg/tests/test_c.py::test_ran", "pkg/tests/test_d.py::test_y[a|b]",
                 "pkg/tests/test_e.py::test_late", "pkg/tests/test_f.py::test_far"]
    alone = {"pkg/tests/test_c.py::test_ran": {"patch": "failed", "old": "passed"},
             "pkg/tests/test_e.py::test_late": {"patch": "passed", "old": "passed"}}
    _task(tmp_path / "run", "a", wrong, fix, developer=developer, tests=["pkg/tests/test_a.py"], developer_runs=alone)
    swept = {"related": 0, "related_files": [], "related_unrun": [], "phases": {"related tests": 30.0}}
    _task(tmp_path / "run", "b", dict(wrong, findings=[], flagged=False, stats=swept), fix,
          developer=["pkg/tests/test_c.py::test_ran"], tests=[])
    _task(tmp_path / "run", "c", wrong, fix)  # a result from before the developer tests were kept: not listed
    _task(tmp_path / "run", "d", dict(wrong, findings=[], flagged=False, stats={}), fix,  # out of time before them
          developer=["pkg/tests/test_c.py::test_ran"], tests=[])
    text = swebench.summary(tmp_path / "run")
    block = text.split("<summary>Where the developer tests each wrong patch fails were</summary>")[1]
    assert block.split("</details>")[0].strip().splitlines() == [
        "Of the 7 developer tests the wrong patches fail (at most 8 a patch): 1 proven by llmproof, 1 in the fix's own "
        "test files (which the check runs), 1 in other test files it ran, 1 in files it chose but had no time for, 2 in "
        "files it didn't choose, 1 in checks that tried no other test files. Run by themselves here, 1 of 2 failed on "
        "the patch and passed on the old code, as llmproof's proof that a change breaks a test needs.", "",
        "- **a**: `pkg/tests/test_a.py::test_given` in the fix's test files; `pkg/tests/test_c.py::test_ran` in file 1 "
        "of the 2 other test files run (here it fails on the patch and passes on the old code); "
        "`pkg/tests/test_d.py::test_y[a/b]` proven; `pkg/tests/test_e.py::test_late` in a file chosen, not run "
        "(here: passed on the patch, passed on the old code); `pkg/tests/test_f.py::test_far` in a file not chosen",
        "- **b**: `pkg/tests/test_c.py::test_ran` in a file not chosen",
        "- **d**: `pkg/tests/test_c.py::test_ran` where no other test files were tried"]
    _task(tmp_path / "old", "c", wrong, fix)
    assert "Where the developer tests" not in swebench.summary(tmp_path / "old")


def test_the_summary_says_why_llmproof_left_out_each_developer_test_it_ran(swebench, tmp_path):
    # 22 December: llmproof left out 48 of scikit-learn's tests a wrong patch broke as "already failing", which run by
    # themselves they weren't. Its reason for each, beside what the test did alone, shows where the proof went wrong.
    stats = {"related": 1, "related_files": ["pkg/tests/test_c.py"], "related_unrun": [],
             "left_out": {"pkg/tests/test_a.py::test_given": "passed on your code in a fresh run",
                          "pkg/tests/test_c.py::test_ran": "fails on the old code too|`x`"}}
    wrong = {"flagged": False, "findings": [], "stats": stats, "verdict": "held"}
    fix = {"flagged": False, "findings": [], "stats": {}, "verdict": "held"}
    developer = ["pkg/tests/test_a.py::test_given", "pkg/tests/test_c.py::test_ran", "pkg/tests/test_c.py::test_held"]
    alone = {"pkg/tests/test_c.py::test_ran": {"patch": "failed", "old": "passed"}}
    _task(tmp_path / "run", "a", wrong, fix, developer=developer, tests=["pkg/tests/test_a.py"], developer_runs=alone)
    text = swebench.summary(tmp_path / "run")
    assert ("- **a**: `pkg/tests/test_a.py::test_given` in the fix's test files, left out: passed on your code in a "
            "fresh run; `pkg/tests/test_c.py::test_ran` in file 1 of the 1 other test files run, left out: fails on the "
            "old code too/'x' (here it fails on the patch and passes on the old code); `pkg/tests/test_c.py::test_held` in "
            "file 1 of the 1 other test files run") in text, text


def test_each_developer_test_runs_by_itself_on_the_patch_and_on_the_old_code(swebench, monkeypatch):
    # 22 December: running a developer test a missed wrong patch fails proves the patch wrong only if it fails on the
    # patch and passes on the old code, as llmproof's proof that a change breaks a test needs
    gits: list = []
    runs: list = []
    argvs: list = []
    said = {("patch", "a.py::test_x"): "FAILED a.py::test_x - assert 1 == 2", ("old", "a.py::test_x"): "PASSED a.py::test_x",
            ("patch", "b.py::test_y[1-2]"): "PASSED b.py::test_y[1-2]",
            ("old", "b.py::test_y[1-2]"): "FAILED b.py::test_y[1-2] - KeyError",
            # run 51157346418: scikit-learn's own settings turn colour on (addopts = --color=yes), and its tests all
            # read "no result"
            ("patch", "d.py::test_c"): "\x1b[31mFAILED\x1b[0m d.py::\x1b[1mtest_c\x1b[0m - assert 0",
            ("old", "d.py::test_c"): "\x1b[32mPASSED\x1b[0m d.py::\x1b[1mtest_c\x1b[0m"}

    def in_group(argv, limit):
        tests = argv[argv.index("no:cacheprovider") + 1:]
        runs.append(tests)
        argvs.append(argv)
        if "a.py::test_gone" in tests:  # a test the tree doesn't have: pytest stops before it runs any
            return "ERROR: not found: /testbed/a.py::test_gone\n", True
        if tests == ["c.py::test_z"]:
            return "ERROR c.py - ImportError: no module named z\n", True
        side = "old" if gits else "patch"
        return "\n".join(said[(side, test)] for test in tests) + "\n", True

    monkeypatch.setattr(swebench, "_in_group", in_group)
    monkeypatch.setattr(swebench, "_git", lambda *args, stdin=None: gits.append(args))
    found = swebench._developer_runs(["a.py::test_x", "a.py::test_gone", "b.py::test_y[1-2]", "c.py::test_z"], "abc")
    assert found == {"a.py::test_x": {"patch": "failed", "old": "passed"},
                     "a.py::test_gone": {"patch": "not found", "old": "not found"},
                     "b.py::test_y[1-2]": {"patch": "passed", "old": "failed"},
                     "c.py::test_z": {"patch": "error", "old": "error"}}
    assert gits == [("checkout", "-q", "abc", "--", "."), ("checkout", "-q", "HEAD", "--", ".")]
    assert runs[:3] == [["a.py::test_x", "a.py::test_gone"], ["a.py::test_x"], ["a.py::test_gone"]]
    gits.clear()
    assert swebench._developer_runs(["d.py::test_c"], "abc") == {"d.py::test_c": {"patch": "failed", "old": "passed"}}
    assert argvs and all("--color=no" in argv for argv in argvs)  # and asked for none
    gits.clear()
    monkeypatch.setattr(swebench.time, "monotonic", lambda: 1e9 if gits else 0.0)  # the time is up after one side
    gits.clear()
    found = swebench._developer_runs(["a.py::test_x"], "abc", limit=60)
    assert found == {"a.py::test_x": {"patch": "failed", "old": "not run"}}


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
