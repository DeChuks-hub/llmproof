"""The false-alarm corpus: every false alarm llmproof has raised, kept as a small project it must now get right.

Each folder in tests/false_alarms/ holds base/ (the commit before), new/ (the files the change wrote) and case.json:
where the false alarm was found, what it was, and the only findings llmproof may report ("only", as [kind, function]
pairs, usually none). The check runs with the command line's own settings, so a fix that holds only with some
option turned off fails here. A case whose change is to JavaScript or TypeScript runs in Node, as
tests/test_javascript.py does, and without Node 22.18 or later it is skipped.
"""

from __future__ import annotations

import json
import sys
from dataclasses import fields
from pathlib import Path

import pytest

from llmproof import jsengine
from llmproof.engine import Options, check

CORPUS = Path(__file__).parent / "false_alarms"
CASES = sorted(p.name for p in CORPUS.iterdir() if (p / "case.json").is_file())
NODE, WHY = jsengine.find_node(None)
JAVASCRIPT = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}


def _files(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): p.read_text(encoding="utf-8")
            for p in sorted(folder.rglob("*")) if p.is_file()}


def _case(name: str) -> dict:
    return json.loads((CORPUS / name / "case.json").read_text(encoding="utf-8"))


def test_every_case_says_where_it_was_found_and_what_it_must_report():
    assert len(CASES) >= 15
    settings = {f.name for f in fields(Options)}
    for name in CASES:
        case = _case(name)
        assert {"found", "alarm", "only"} <= set(case) <= {"found", "alarm", "only", "options"}, name
        assert set(case.get("options", {})) <= settings - {"path", "python", "jobs"}, name
        assert (CORPUS / name / "base").is_dir() and (CORPUS / name / "new").is_dir(), name


@pytest.mark.parametrize("name", CASES)
def test_a_false_alarm_llmproof_once_raised_stays_fixed(make_repo, name):
    case = _case(name)
    if NODE is None and any(p.suffix in JAVASCRIPT for p in (CORPUS / name / "new").rglob("*")):
        pytest.skip(f"its change is to JavaScript or TypeScript, which needs Node 22.18 or later: {WHY}")
    repo = make_repo(_files(CORPUS / name / "base"), _files(CORPUS / name / "new"))
    result = check(Options(path=str(repo), python=sys.executable, jobs=1, **case.get("options", {})))
    assert not result.stopped, result.stopped
    found = sorted([f.kind, f.function.rsplit(".", 1)[1]] for f in result.findings)
    assert found == sorted(case["only"]), "\n".join(
        [f"the false alarm was: {case['alarm']}"] + [f"{f.kind}: {f.call} -> {f.actual}" for f in result.findings])
    for f in result.findings:  # a test for a gap in your tests pins what your code does, never an accident
        if f.kind in ("untested", "weak-tests"):
            assert "pytest.raises" not in f.test_source, f"{f.call}: {f.expected}"


def test_the_same_change_gives_the_same_report_twice(make_repo, tmp_path):
    # C2: the same input, checked from scratch twice, gives the same verdict, findings, tests and counts.
    from llmproof import report

    case = CORPUS / "made-up-dict-key"
    reports = []
    for name in ("first", "second"):
        repo = make_repo(_files(case / "base"), _files(case / "new"), name=name)
        data = report.to_json(check(Options(path=str(repo), python=sys.executable, jobs=1)))
        data["stats"] = {k: v for k, v in data["stats"].items() if k not in ("seconds", "phases")}
        data.pop("base")  # names each repository's own commit
        data["summary"] = data["summary"].split(" in ")[0]  # the time it took
        reports.append(data)
    assert reports[0] == reports[1]

