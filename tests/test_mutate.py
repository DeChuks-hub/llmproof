"""Planting bugs: only on changed lines, always valid Python, formatting and comments kept."""

from __future__ import annotations

import ast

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
