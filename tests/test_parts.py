"""The parts CI runs these tests in, on the systems where all of them take longer than a job may: every test, once."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from conftest import part_of

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("tests, count", [(10, 1), (10, 3), (1470, 3), (2, 3), (0, 2)])
def test_the_parts_are_every_test_once_and_as_many_each(tests, count):
    parts = [part_of(list(range(tests)), f"{at}/{count}") for at in range(1, count + 1)]
    assert sorted(sum(parts, [])) == list(range(tests))
    assert max(map(len, parts)) - min(map(len, parts)) <= 1


@pytest.mark.parametrize("part", ["0/3", "4/3", "1", "1/0", "a/b", ""])
def test_a_part_that_is_none_is_refused_and_never_run_as_fewer_tests(part):
    with pytest.raises(pytest.UsageError, match="--part"):
        part_of([1, 2, 3], part)


def _workflow(name: str) -> str:
    path = ROOT / ".github" / "workflows" / name
    if not path.is_file():
        pytest.skip("the source archive has no workflows")
    return path.read_text(encoding="utf-8")


def _all_of(parts: list) -> bool:
    return parts == [f"{at}/{len(parts)}" for at in range(1, len(parts) + 1)]


def test_ci_runs_every_part_on_each_system_it_splits():
    # Run 51492594064 (24 December) ended Windows at its 45 minutes, with 99% of the tests passed. Run 51869716529 (26 December) ended
    # Linux's job with coverage there: from then on every system runs the tests in parts.
    text = _workflow("ci.yml")
    by_hand, on_a_push = re.findall(r"include: .*'workflow_dispatch' && '(\[.*?\])' \|\| '(\[.*?\])'", text)[0]
    for jobs, systems in ((json.loads(by_hand), {"ubuntu-24.04", "windows-latest", "macos-latest"}), (json.loads(on_a_push), {"ubuntu-24.04"})):
        parts: dict = {}
        for job in jobs:
            parts.setdefault((job["os"], job["python-version"]), []).append(job["part"])
        assert {job["os"] for job in jobs} == systems
        assert all(map(_all_of, parts.values())), parts
    listed, = re.findall(r"^        part: (\[.*\])$", text, re.M)  # of each pair of the lists beside it: Linux with the newer Pythons
    assert _all_of(json.loads(listed)) and len(json.loads(listed)) > 1
    assert "PART: ${{ matrix.part }}" in text and '--part "$PART"' in text


def test_the_source_archives_tests_run_in_parts_too():
    job = _workflow("security.yml").split("\n  release-files:\n")[1].split("\n  go:\n")[0]  # 32 minutes on 26 December, 18 the week before
    listed, = re.findall(r"^        part: (\[.*\])$", job, re.M)
    assert _all_of(json.loads(listed)) and len(json.loads(listed)) > 1
    assert "PART: ${{ matrix.part }}" in job and 'pytest -q -p no:cacheprovider --part "$PART"' in job
