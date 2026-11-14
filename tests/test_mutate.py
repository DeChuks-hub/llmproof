"""Planting bugs: only on changed lines, always valid Python, formatting and comments kept."""

from __future__ import annotations

import ast
import json
import subprocess
import sys

import pytest

from llmproof import mutate
from llmproof.targets import Target

SOURCE = '''def price(total: float, quantity: int) -> float:
    if quantity >= 10 and total > 0:  # bulk orders
        total = total * 0.9
    return round(total, 2)
'''


def _mutants(tmp_path, source, changed, **limits):
    (tmp_path / "shop.py").write_text(source, encoding="utf-8")
    target = Target("shop.py", "shop", "", "price", 1, len(source.splitlines()), changed=changed)
    return mutate.generate(tmp_path, [target], **limits)


def test_mutants_touch_only_changed_lines_and_keep_comments(tmp_path):
    mutants = _mutants(tmp_path, SOURCE, {2}, per_function=30, total=30)
    assert mutants and {m.line for m in mutants} == {2}
    afters = {m.after for m in mutants}
    assert "if quantity > 10 and total > 0:  # bulk orders" in afters  # boundary moved
    assert "if quantity >= 10 or total > 0:  # bulk orders" in afters  # logic swapped
    assert "if quantity >= 11 and total > 0:  # bulk orders" in afters  # constant nudged
    assert "if not (quantity >= 10 and total > 0):  # bulk orders" in afters  # condition flipped
    original = SOURCE.splitlines()
    for m in mutants:
        ast.parse(m.source)
        lines = m.source.splitlines()
        assert lines[:1] + lines[2:] == original[:1] + original[2:]


def test_boundaries_come_first_and_the_cap_is_respected(tmp_path):
    mutants = _mutants(tmp_path, SOURCE, {2, 3, 4}, per_function=4, total=4)
    assert len(mutants) == 4
    assert mutants[0].op == "boundary"
    assert [m.id for m in mutants] == ["m1", "m2", "m3", "m4"]


def test_annotations_and_docstrings_are_never_mutated(tmp_path):
    source = 'def price(flag: Literal[True]) -> bool:\n    """Is it True?"""\n    return flag is True\n'
    mutants = _mutants(tmp_path, source, {1, 2, 3}, per_function=30, total=30)
    assert mutants and {m.line for m in mutants} == {3}


def test_lines_marked_no_mutate_are_left_alone(tmp_path):
    source = SOURCE.replace("# bulk orders", "# bulk orders  # pragma: no mutate")
    mutants = _mutants(tmp_path, source, {2, 4}, per_function=30, total=30)
    assert mutants and {m.line for m in mutants} == {4}


def test_a_proposed_bug_is_applied_to_exactly_one_place(tmp_path):
    (tmp_path / "shop.py").write_text(SOURCE, encoding="utf-8")
    target = Target("shop.py", "shop", "", "price", 1, 4, changed={2, 4})
    m = mutate.from_line_edit(tmp_path, target, 4, "round(total, 2)", "int(total)", "drops the cents")
    assert m is not None and m.after == "return int(total)" and m.origin == "llm"
    assert mutate.from_line_edit(tmp_path, target, 3, "0.9", "0.8", "unchanged line") is None
    assert mutate.from_line_edit(tmp_path, target, 2, "nothing like this", "x", "no match") is None
    # G4: an edit that leaves the code as it was is no bug, and one that isn't Python can't be planted
    assert mutate.from_line_edit(tmp_path, target, 4, "round(total, 2)", "round(total,2)", "spacing only") is None
    assert mutate.from_line_edit(tmp_path, target, 4, "round(total, 2)", "round(total, 2", "unclosed") is None


def test_a_not_is_taken_away_to_plant_a_bug(tmp_path):
    # G4: no test's changed line had a `not` for the negate operator to take away.
    source = ("def price(total: float, member: bool) -> float:\n    if not member:\n        return total\n"
              "    return total * 0.9\n")
    planted = {m.after: m.op for m in _mutants(tmp_path, source, {2}, per_function=30, total=30)}
    assert planted.get("if member:") == "negate", planted


def test_an_entry_added_to_a_table_can_be_deleted(tmp_path):
    # Found on a real repository: the only changed line in the function was a new entry in a lookup table.
    source = "def price(code):\n    table = {\n        'a': 1,\n        'b': 2,  # new\n    }\n    return table[code]\n"
    mutants = _mutants(tmp_path, source, {4}, per_function=30, total=30)
    assert [(m.op, m.line, m.after) for m in mutants] == [("entry", 4, "# new")]
    assert "'b'" not in mutants[0].source and mutants[0].description == "line 4: `'b': 2,  # new` -> `# new`"
    ast.parse(mutants[0].source)
    same_line = _mutants(tmp_path, "def price(code):\n    return {'a': 1, 'b': 2}[code]\n", {2}, per_function=30,
                         total=30)
    assert same_line and "entry" not in {m.op for m in same_line}  # entries that share a line are left alone


SWITCHY = '''"""Prices."""
from __future__ import annotations

NOTE = """
  kept as written
"""


def price(total: float, quantity: int) -> float:
    """The price after the bulk discount."""
    if quantity >= 10 and total > 0:
        total = total * 0.9
    return round(total, 2)


def banner(width: int) -> str:
    text = """
    Box
      shop"""
    return text * (width > 0)


class Base:
    def size(self) -> int:
        return 1


class Box(Base):
    @staticmethod
    def double(x: int) -> int:
        return x * 2

    def size(self) -> int:
        return super().size() + 1 if self else 0

    def items(self, n: int):
        for i in range(n):
            if i % 2 == 0:
                yield i
'''

DRIVER = '''import importlib, json, sys


def calls(m):
    return [lambda: m.price(100.0, 10), lambda: m.price(100.0, 9), lambda: m.price(0.0, 12),
            lambda: m.price(-1.0, 10), lambda: m.banner(2), lambda: m.banner(0), lambda: m.Box.double(3),
            lambda: m.Box().size(), lambda: list(m.Box().items(5)), lambda: m.price.__doc__, lambda: m.NOTE]


def results(m):
    row = []
    for call in calls(m):
        try:
            row.append(repr(call()))
        except Exception as exc:
            row.append(type(exc).__name__)
    return row


switched = importlib.import_module("switched")
out = {}
for pick in sys.argv[1:] + [None]:
    alone = importlib.import_module("original" if pick is None else "mutant_" + pick)
    switched._llmproof_active = pick
    out[str(pick)] = [results(switched), results(alone)]
print(json.dumps(out))
'''


def _targets(source: str, header: bool = False) -> list[Target]:
    """Every function in ``source`` but Base.size, with its body (and its def line, if ``header``) changed."""
    tree = ast.parse(source)
    return [Target("shop.py", "shop", "", qualname, fn.lineno, fn.end_lineno,
                   changed=set(range(fn.lineno + (not header), fn.end_lineno + 1)))
            for qualname, fn in mutate.functions_in(tree) if qualname != "Base.size"]


def test_one_switched_module_runs_each_planted_bug_by_its_flag(tmp_path):
    (tmp_path / "shop.py").write_text(SWITCHY, encoding="utf-8")
    mutants = mutate.generate(tmp_path, _targets(SWITCHY), per_function=30, total=200)
    switched, ids = mutate.switch(SWITCHY, mutants)
    assert len(mutants) > 20 and set(ids) == {m.id for m in mutants}
    for name, text in [("switched", switched), ("original", SWITCHY)] + [(f"mutant_{m.id}", m.source) for m in mutants]:
        (tmp_path / f"{name}.py").write_text(text, encoding="utf-8")
    (tmp_path / "driver.py").write_text(DRIVER, encoding="utf-8")
    done = subprocess.run([sys.executable, "driver.py", *ids], cwd=tmp_path, capture_output=True, text=True,
                          timeout=60)
    out = json.loads(done.stdout)
    assert len(out) == len(ids) + 1
    assert all(mine == alone for mine, alone in out.values())  # the flag runs exactly that planted bug, or none
    assert len({json.dumps(alone) for _, alone in out.values()}) > 10  # and they really differ


def test_a_planted_bug_outside_a_body_is_not_switched(tmp_path):
    source = ("COUNT = 0\n\n\ndef bump(step: int) -> int:\n    global COUNT\n    COUNT += step\n    return COUNT\n\n\n"
              "def flag(on=True):\n    return on\n")
    (tmp_path / "shop.py").write_text(source, encoding="utf-8")
    mutants = mutate.generate(tmp_path, _targets(source, header=True), per_function=30, total=200)
    _, ids = mutate.switch(source, mutants)
    assert {m.after for m in mutants if m.qualname == "flag"} == {"def flag(on=False):", "return None"}
    # A default value is set once, when the function is made, and copies of `global COUNT` can't share one body.
    assert ids == [m.id for m in mutants if m.after == "return None" and m.qualname == "flag"]


@pytest.mark.skipif(sys.version_info < (3, 11), reason="pyproject.toml is read with tomllib, new in 3.11")
def test_your_operators_come_from_pyproject_and_only_as_plain_text(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.llmproof]\noperators = [\n'
        '  {find = "timezone.utc", replace = "None", why = "a naive datetime"},\n'
        '  {find = "", replace = "x"},\n'
        '  {find = "a", replace = "a"},\n'
        '  {find = "b", replace = 3},\n'
        ']\n', encoding="utf-8")
    ops, notes = mutate.operators(tmp_path)
    assert ops == [{"find": "timezone.utc", "replace": "None", "why": "a naive datetime"}]
    assert len(notes) == 3 and all(n.startswith("left out operator") for n in notes)
    source = "def stamp(year):\n    return datetime(year, 1, 1, tzinfo=timezone.utc)\n"
    (tmp_path / "shop.py").write_text(source, encoding="utf-8")
    target = Target("shop.py", "shop", "", "stamp", 1, 2, changed={2})
    [m] = mutate.from_operators(tmp_path, [target], ops)
    assert (m.after, m.origin, m.why) == ("return datetime(year, 1, 1, tzinfo=None)", "yours", "a naive datetime")
    assert mutate.operators(tmp_path / "missing") == ([], [])
