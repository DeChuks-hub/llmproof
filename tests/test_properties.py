"""Properties, checked with Hypothesis on generated cases: the diff parser, the guard on file names
from git, the recipes that carry values between processes and into tests, and the input plans."""

from __future__ import annotations

import ast
import datetime
import decimal
import difflib
import json
import os
import typing
from pathlib import Path

import pytest

hypothesis = pytest.importorskip("hypothesis")  # a dev dependency: the source archive's own run may lack it
from hypothesis import HealthCheck, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from llmproof import _harness as h  # noqa: E402
from llmproof import gitdiff, render  # noqa: E402

FAST = settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])

# ---------------------------------------------------------------- the diff parser

lines = st.lists(st.sampled_from(["a = 1", "b = 2", "return x", "pass", "", "# note", "x += 1"]), max_size=12)


@FAST
@given(lines, lines)
def test_the_changed_lines_are_exactly_the_lines_the_diff_adds(old, new):
    diff = "\n".join(["diff --git a/f.py b/f.py"] + list(difflib.unified_diff(old, new, "a/f.py", "b/f.py", n=0,
                                                                             lineterm="")))
    added, deleted, line = set(), set(), 0
    for row in diff.splitlines():
        if row.startswith("@@"):
            start, _, count = row.split(" ")[2][1:].partition(",")
            line = int(start)
            if count == "0":
                deleted.add(line)
        elif row.startswith("+") and not row.startswith("+++"):
            added.add(line)
            line += 1
    files = gitdiff.parse_diff(diff)
    if old == new:
        assert files == []
    else:
        [changed] = files
        assert (changed.path, changed.lines, changed.deletions) == ("f.py", added, deleted)


# ---------------------------------------------------------------- names from a git tree

part = st.lists(st.sampled_from(list("ab.:\\/ ") + ["CON", "nul", "Aux", "com1", "LPT9", ".git", ".."]),
                max_size=4).map("".join)


@FAST
@given(st.lists(part, min_size=1, max_size=4))
def test_a_name_git_allows_is_written_inside_the_export_folder_or_not_at_all(tmp_path_factory, parts):
    folder = tmp_path_factory.getbasetemp() / "export"
    if gitdiff.safe_parts(tuple(parts)):
        target = folder.joinpath(*parts)
        assert gitdiff._inside(target, folder), parts
        if os.name == "nt":  # a device name is no file at all: writing "nul.py" writes nowhere
            assert all(p.split(".")[0].upper().rstrip(" ") not in gitdiff.WINDOWS_DEVICES for p in parts), parts


# ---------------------------------------------------------------- recipes

values = st.recursive(
    st.none() | st.booleans() | st.integers(-10**12, 10**12) | st.floats(allow_nan=False) | st.text(max_size=20)
    | st.binary(max_size=8),
    lambda inner: st.lists(inner, max_size=4) | st.tuples(inner, inner)
    | st.dictionaries(st.text(max_size=5) | st.integers(-5, 5), inner, max_size=3)
    | st.frozensets(st.integers(-5, 5), max_size=3) | st.sets(st.text(max_size=3), max_size=3),
    max_leaves=12)


@FAST
@given(values)
def test_a_recipe_rebuilds_exactly_the_value_it_was_made_from(value):
    recipe = h.to_recipe(value)
    assert recipe is not None
    json.dumps(recipe)  # it travels between processes as JSON
    assert h.build(recipe) == value and type(h.build(recipe)) is type(value)


literal_values = st.recursive(
    st.none() | st.booleans() | st.integers(-10**12, 10**12) | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(max_size=20) | st.binary(max_size=8),
    lambda inner: st.lists(inner, max_size=4) | st.tuples(inner, inner)
    | st.dictionaries(st.text(max_size=5), inner, max_size=3) | st.sets(st.integers(-5, 5), min_size=1, max_size=3),
    max_leaves=12)


@FAST
@given(literal_values)
def test_the_code_a_test_is_written_with_means_exactly_the_recorded_value(value):
    # A proof asserts a recorded value: the source written into the test must read back as that value.
    source = render.value(h.to_recipe(value), render.Imports())
    assert ast.literal_eval(source) == value


# ---------------------------------------------------------------- input plans

TYPES = [int, str, float, bool, bytes, list[int], dict[str, int], typing.Optional[int], tuple[int, str],
         decimal.Decimal, datetime.date, typing.Literal["a", "b"], set[str], Path]


@FAST
@given(st.lists(st.sampled_from(TYPES), min_size=1, max_size=3), st.integers(0, 2**32), st.integers(1, 40))
def test_an_input_plan_is_the_same_for_a_seed_and_holds_only_distinct_buildable_valid_inputs(types, seed, count):
    params = []
    for n, tp in enumerate(types):
        spec, declared = h.describe(tp)
        params.append(h.Param(f"p{n}", "POSITIONAL_OR_KEYWORD", spec, declared, None, str(tp), tp))
    rows = h.plan(params, count, h.Gen(seed))
    assert rows == h.plan(params, count, h.Gen(seed))  # the same seed, the same inputs: every finding replays
    assert 1 <= len(rows) <= count
    assert len({json.dumps(r, sort_keys=True) for r in rows}) == len(rows)
    for row in rows:
        assert len(row) == len(params) and all(h._fits(recipe, p) for recipe, p in zip(row, params))
