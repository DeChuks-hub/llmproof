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


def test_ci_runs_every_part_on_each_system_it_splits():
    # Run 51492594064 (24 December) ended Windows at its 45 minutes, with 99% of the tests passed
    workflow = ROOT / ".github" / "workflows" / "ci.yml"
    if not workflow.is_file():
        pytest.skip("the source archive has no workflows")
    text = workflow.read_text(encoding="utf-8")
    by_hand, = re.findall(r"include: .*'workflow_dispatch' && '(\[.*?\])'", text)
    jobs = json.loads(by_hand)
    parts: dict = {}
    for job in jobs:
        parts.setdefault((job["os"], job["python-version"]), []).append(job.get("part"))
    assert {job["os"] for job in jobs} == {"ubuntu-24.04", "windows-latest", "macos-latest"}
    for system, found in parts.items():
        assert found == [None] or found == [f"{at}/{len(found)}" for at in range(1, len(found) + 1)], system
    assert "PART: ${{ matrix.part }}" in text and '--part "$PART"' in text
