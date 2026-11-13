"""Properties, checked with Hypothesis on generated cases: the diff parser, the guard on file names
from git, the recipes that carry values between processes and into tests, and the input plans."""

from __future__ import annotations

import ast
import datetime
import decimal
import difflib
import json
import os
import re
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


# ---------------------------------------------------------------- escaping and redaction (C3, for T2 and T7)

ANY_TEXT = st.text(alphabet=st.characters(codec="utf-8", exclude_categories=["Cs"]), max_size=200)
HOSTILE = st.sampled_from(["@everyone", "<img src=x>", "[a](https://evil.example)", "![i](https://evil.example/i)",
                           "`", "``", "|", "\n::error::x", "\x1b[2J", "\r", "<!-- -->", "</details>", "</summary>"])
HOSTILE_TEXT = st.lists(st.one_of(ANY_TEXT, HOSTILE), max_size=6).map("".join)
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")
TEMPLATE_TAGS = ("<!-- llmproof -->", "<details>", "</details>", "<summary>", "</summary>")


def _outside_code(markdown: str) -> str:
    """What GitHub renders outside code: a line opening an HTML block (<details>...) is HTML up to the next
    blank line, where backticks make no code span, and only <code> elements hold text safely."""
    out, fence, html = [], None, False
    for line in markdown.splitlines():
        stripped = line.strip()
        if fence:
            if stripped and set(stripped) == {"`"} and len(stripped) >= len(fence):
                fence = None
            continue
        if not stripped:
            html = False
        elif not html and re.match(r"<(details|summary)[\s>/]", stripped, re.I):
            html = True
        if html:
            out.append(re.sub(r"<code>[^<]*</code>", "", line))
            continue
        if stripped.startswith("```"):
            fence = stripped[: len(stripped) - len(stripped.lstrip("`"))]
            continue
        out.append(CODE_SPAN.sub("", line))
    text = "\n".join(out)
    for tag in TEMPLATE_TAGS:
        text = text.replace(tag, "")
    return text


@FAST
@given(HOSTILE_TEXT)
def test_plain_text_is_one_line_with_no_control_characters(text):
    from llmproof import report

    shown = report.plain(text)
    assert "\n" not in shown and "\r" not in shown
    assert not any(ord(c) < 32 or 127 <= ord(c) < 160 for c in shown if c != "\t") and "\t" not in shown


@FAST
@given(HOSTILE_TEXT)
def test_a_code_span_holds_any_text_whole(text):
    from llmproof import report

    span = report._code(text)
    assert "\n" not in span and CODE_SPAN.fullmatch(span), span


@FAST
@given(st.lists(HOSTILE_TEXT, min_size=8, max_size=8))
def test_no_text_from_a_report_reaches_a_comment_outside_code(texts):
    from llmproof import report
    from llmproof.engine import Finding, Result

    function, file, call, label, value, test, command, note = texts
    finding = Finding("changed", function, file, 3, "Behaviour changed", call, [(label, value)], value, value,
                      {"file": file, "line": 4, "code": value}, file, "t", test, command, value)
    result = Result(base=note, changed=["m.f"], findings=[finding], notes=[note])
    for live in (result, Result(base=note, stopped=note), Result(base=note)):
        markdown = report.comment(report.from_json(json.loads(json.dumps(report.to_json(live)))))
        outside = _outside_code(markdown)
        for marker in ("<", "@", "](", "\x1b"):
            assert marker not in outside, (marker, outside)


@FAST
@given(ANY_TEXT, ANY_TEXT, st.sampled_from(["ghp_", "github_pat_", "sk-ant-", "xoxb-", "AKIA"]))
def test_a_token_anywhere_in_any_text_is_redacted_and_redacting_twice_changes_nothing(before, after, prefix):
    from llmproof import redact

    body = {"ghp_": "A1b2C3d4" * 5, "github_pat_": "A1b2C3d4_" * 6, "sk-ant-": "A1b2C3d4" * 4, "xoxb-": "123-abcDEF-9",
            "AKIA": "ABCDEFGHIJ234567"}[prefix]
    token = prefix + body
    once, count = redact.text(f"{before} {token} {after}")
    assert token not in once and count >= 1
    assert redact.text(once)[0] == once


# ---------------------------------------------------------------- planted bugs across Python's syntax

# Functions in the syntax of each Python from 3.9 to 3.14. Only those the running Python reads take part, so the
# full matrix (full.yml: 3.9 to 3.15) puts each through the Python it was written for.
SYNTAX = [
    "def add(a: int, b: int) -> int:\n    total = a + b\n    if total > 10 and a < b:\n        return total - 1\n    return total\n",
    "def pick(xs: list, n: int) -> list:\n    return [x * 2 for x in xs if x % n == 0]\n",
    "def walrus(xs: list) -> int:\n    if (n := len(xs)) > 3:\n        return n\n    return -n\n",
    "def label(n: int) -> str:\n    return f\"{n:>4} items\" if n != 1 else 'one item'\n",
    "def posonly(a, /, b=2, *, c=3):\n    return a * b - c\n",
    "def entries() -> dict:\n    return {\n        'a': 1,\n        'b': 2,\n    }\n",
    "async def later(x: int) -> int:\n    return x + 1\n",
    "def kind(v):\n    match v:\n        case [x, y]:\n            return x + y\n        case {'k': k}:\n            return k\n        case _:\n            return None\n",  # 3.10
    "def handle(f):\n    try:\n        return f()\n    except* ValueError:\n        return 1\n",  # 3.11
    "def first[T](xs: list[T]) -> T | None:\n    return xs[0] if xs else None\n",  # 3.12
    "def quote(name: str) -> str:\n    return f\"{f'{name!r}'}\" + \"!\"\n",  # 3.12: quotes nest
    "def typed[T = int](x: T) -> T:\n    return x * 2\n",  # 3.13: a type parameter's default
    "def bare(f):\n    try:\n        return f()\n    except ValueError, TypeError:\n        return 0\n",  # 3.14
]


def _reads(source: str) -> bool:
    try:
        ast.parse(source)
    except SyntaxError:
        return False
    return True


READABLE = [s for s in SYNTAX if _reads(s)]


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow,
                                                                  HealthCheck.function_scoped_fixture])
@given(st.lists(st.sampled_from(READABLE), min_size=1, max_size=4, unique=True))
def test_every_planted_bug_is_python_and_stays_inside_its_function(tmp_path_factory, functions):
    # C3: a planted bug that isn't Python would be "caught" by every test for the wrong reason, and one outside
    # its function would test something the change didn't touch. Every mutant, and the switched module holding
    # them, must parse on the Python that made them, and differ from your code only inside the bug's function.
    from llmproof import mutate
    from llmproof.targets import Target

    source = "\n\n".join(functions)
    folder = tmp_path_factory.mktemp("planted")
    (folder / "shop.py").write_text(source, encoding="utf-8")
    spans = {q: (fn.lineno, fn.end_lineno) for q, fn in mutate.functions_in(ast.parse(source))}
    targets = [Target("shop.py", "shop", "", q, lo, hi, changed=set(range(lo + 1, hi + 1))) for q, (lo, hi) in spans.items()]
    mutants = mutate.generate(folder, targets, per_function=30, total=200)
    old = source.splitlines()
    for m in mutants:
        ast.parse(m.source)
        new = m.source.splitlines()
        moved = [op for op in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes() if op[0] != "equal"]
        lo, hi = spans[m.qualname]
        assert moved and all(lo <= i1 + 1 and i2 <= hi for _, i1, i2, _, _ in moved), (m.qualname, m.description)
    switched, _ = mutate.switch(source, mutants)
    ast.parse(switched)


# ---------------------------------------------------------------- the operators in pyproject.toml

TOML_TEXT = st.text(st.characters(blacklist_categories=("Cs",)), max_size=30)  # TOML holds no lone surrogate
FIELD = st.one_of(st.none(), TOML_TEXT, st.integers(-5, 300), st.booleans())
ENTRY = st.fixed_dictionaries({}, optional={"find": FIELD, "replace": FIELD, "why": FIELD})


def _toml(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    # JSON's escapes are TOML's, but for characters past U+FFFF, which ensure_ascii would write as surrogate pairs,
    # and DEL, which JSON leaves as it is and TOML allows only escaped
    return str(value) if isinstance(value, int) else json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


@pytest.mark.skipif(not hasattr(__import__("sys"), "version_info") or __import__("sys").version_info < (3, 11),
                    reason="Python reads TOML from 3.11 on")
@FAST
@given(st.lists(ENTRY, max_size=6), st.sampled_from(["tables", "not a list", "llmproof not a table", "tool not a table"]))
def test_any_operators_in_pyproject_are_read_or_left_out_with_a_note_never_a_traceback(tmp_path_factory, entries, shape):
    # C3: pyproject.toml comes with the pull request, so its [tool.llmproof] operators can be anything at all.
    from llmproof import mutate

    folder = tmp_path_factory.mktemp("operators")
    if shape == "tables":
        text = "".join("[[tool.llmproof.operators]]\n" + "".join(f"{k} = {_toml(v)}\n" for k, v in e.items() if v is not None)
                       for e in entries)
    elif shape == "not a list":
        text = '[tool.llmproof]\noperators = "find this"\n'
    elif shape == "llmproof not a table":
        text = "# tool.llmproof's operators\n[tool]\nllmproof = 5\n"
    else:
        text = "# tool.llmproof's operators\ntool = 3\n"
    (folder / "pyproject.toml").write_text(text or "# tool.llmproof\n", encoding="utf-8")
    found, notes = mutate.operators(folder)
    for op in found:
        assert 0 < len(op["find"]) <= 200 and len(op["replace"]) <= 200 and op["find"] != op["replace"]
        assert "\n" not in op["find"] + op["replace"] and isinstance(op["why"], str)
    if shape == "tables" and len(entries) <= mutate.OPERATOR_LIMIT:
        left_out = [n for n in notes if n.startswith("left out operator")]
        assert len(found) + len(left_out) == len(entries)
