"""The input a finding is shown on is as short, and as much like an ordinary call, as llmproof can make it.

Found on 24 December 2026: a finding on `score({'d': {'\\n': 266, 'odrwnwiraivpr': 5}}, 'd', '\\n')`, where
`score({'a': {'b': 0}}, 'a', 'b')` shows the same. Each value was made simpler on its own, and one that a table and an
argument share can't be: `'d'` alone made `'a'` is another key.
"""

from __future__ import annotations

import json
import sys
import time

import pytest

from llmproof import report, simpler
from llmproof.engine import Options, check


def v(value):
    return {"v": value}


def table(**items):
    return {"d": [[v(key), value] for key, value in items.items()]}


def test_a_value_that_several_places_share_is_changed_in_all_of_them():
    typical = [table(hello=table(hello=v(3))), v("hello"), v("hello")]
    row = [table(d={"d": [[v("\n"), v(266)], [v("odrwn"), v(5)]]}), v("d"), v("\n")]
    rows = simpler.rows(row, typical)
    assert [table(a={"d": [[v("\n"), v(266)], [v("odrwn"), v(5)]]}), v("a"), v("\n")] in rows
    assert [table(d={"d": [[v("a"), v(266)], [v("odrwn"), v(5)]]}), v("d"), v("a")] in rows
    assert [table(hello={"d": [[v("\n"), v(266)], [v("odrwn"), v(5)]]}), v("hello"), v("\n")] in rows  # as a typical call has it
    assert [table(d=table(odrwn=v(5))), v("d"), v("\n")] in rows and [table(d={"d": []}), v("d"), v("\n")] in rows
    assert [table(d={"d": [[v("\n"), v(0)], [v("odrwn"), v(5)]]}), v("d"), v("\n")] in rows


def test_a_text_that_holds_another_keeps_holding_it():
    typical = [v("hello"), v("hello")]
    rows = simpler.rows([v("kq--wjx--mz"), v("--")], typical)
    assert [v("kqawjxamz"), v("a")] in rows  # the separator, wherever it is
    assert [v("--"), v("--")] in rows and [v("----"), v("--")] in rows and [v("a--b--c"), v("--")] in rows


@pytest.mark.parametrize("value, among", [
    (v(9000), [v(0), v(1), v(4500), v(8999)]), (v(-40), [v(0), v(-1), v(40), v(-20), v(-39)]), (v(1), [v(0)]), (v(0), []), (v(True), []),
    (v(None), []), (v("hello, wörld"), [v(""), v("a"), v("hello,"), v(" wörld"), v("hello, warld")]), (v("a"), [v("")]), (v(""), []),
    ({"f": "123.45"}, [{"f": "0.0"}, {"f": "1.0"}, {"f": "100.0"}, {"f": "123.0"}, {"f": "123.5"}]), ({"f": "nan"}, []), ({"f": "inf"}, []),
    ({"b": "010203"}, [{"b": ""}, {"b": "01"}]), ({"dec": "12.5"}, [{"dec": "0"}, {"dec": "1"}]),
    ({"l": [v(5), v(6)]}, [{"l": []}, {"l": [v(6)]}, {"l": [v(5)]}, {"l": [v(0), v(6)]}, {"l": [v(5), v(0)]}]),
    ({"t": [v("qq"), v(6)]}, [{"t": [v("a"), v(6)]}, {"t": [v("qq"), v(0)]}]),
    ({"new": ["shop", "Item", {"name": v("qq"), "tags": {"l": [v("x")]}}]},
     [{"new": ["shop", "Item", {"name": v("a"), "tags": {"l": [v("x")]}}]}, {"new": ["shop", "Item", {"name": v("qq"), "tags": {"l": []}}]}]),
])
def test_simpler_values_of_the_same_sort(value, among):
    usual = [{"path": "."}]  # a typical value of another sort, which says nothing of these
    rows = [one for one in simpler.rows([value], usual) if one != usual]
    assert all([one] in rows for one in among), rows
    assert among or rows == []


def test_simpler_rows_move_towards_a_typical_call_first():
    typical = [{"f": "2.5"}, v(3), v(True), v(False)]
    row = [{"f": "123.45"}, v(9000), v(False), v(True)]
    rows = simpler.rows(row, typical)
    assert rows[:4] == sorted(([row[0], *typical[1:]], [typical[0], row[1], *typical[2:]], [*typical[:2], row[2], typical[3]],
                               [*typical[:3], row[3]]), key=lambda made: len(json.dumps(made)))  # all but one of them as usual
    assert [typical[0], *row[1:]] in rows and [*row[:3], typical[3]] in rows


def test_true_is_not_one_to_a_reader():
    on, one = [{"d": [[v("active"), v(True)]]}], [{"d": [[v("active"), v(1)]]}]
    assert simpler.weight(on, on) < simpler.weight(one, on)
    assert simpler.rows(one, on)[0] == on and simpler.rows(on, on)[:1] != [one]


def test_the_texts_of_an_input_become_letters_in_turn():
    typical = [{"l": []}, v("hello")]
    row = [{"l": [table(qy=v(0), hello=v(0)), table(b=v(0), a=v(0)), table(qy=v(0))]}, v("hello")]
    assert [{"l": [table(a=v(0), hello=v(0)), table(b=v(0), c=v(0)), table(a=v(0))]}, v("hello")] in simpler.rows(row, typical)


def test_the_one_item_that_matters_is_found_in_a_step_even_in_a_huge_list():
    typical = [{"l": [v("hello")]}]
    row = [{"l": [v(f"order {n}") for n in range(20)]}]
    rows = simpler.rows(row, typical)
    assert all([{"l": [v(f"order {n}")]}] in rows for n in range(20))
    started = time.perf_counter()
    huge = simpler.rows([{"l": [table(name=v(f"order {n}"), size=v(n)) for n in range(1500)]}], typical)
    assert len(huge) == 60 and time.perf_counter() - started < 10


def test_no_simpler_row_is_longer_or_has_one_key_twice():
    typical = [{"d": [[v(3), v("hello")]]}, v(3)]
    rows = simpler.rows([{"d": [[v(0), v("x")], [v(7), v("y")], [v(1), v("z")]]}, v(7)], typical)
    assert rows and all(len({json.dumps(key) for key, _ in made[0]["d"]}) == len(made[0]["d"]) for made in rows)
    weights = [simpler.weight(made, typical) for made in rows]
    assert weights == sorted(weights) and weights[-1] < simpler.weight([{"d": [[v(0), v("x")], [v(7), v("y")], [v(1), v("z")]]}, v(7)], typical)
    assert simpler.rows(typical, typical) == []  # nothing is more ordinary than that
    assert len(simpler.rows([{"l": [v(n) for n in range(100, 400)]}], [{"l": [v(1)]}])) <= 60


def test_of_inputs_as_long_as_one_another_the_plainest_counts_as_the_simplest():
    typical = [v("hello")]
    texts = ["a", "b", "H", ".", "7", "/", "\n", "é"]
    assert sorted(texts, key=lambda text: simpler.weight([v(text)], typical)) == texts
    keys = [{"d": [[v(key), v(0)]]} for key in ("a", "", "abc")]  # score({'': 0}, '') looks as if an empty name were the trouble
    assert sorted(keys, key=lambda one: simpler.weight([one], typical)) == keys
    assert simpler.weight([v("")], typical) < simpler.weight([v("a")], typical)


def test_changes_that_each_hold_are_made_together():
    row = [{"l": [v(5), v(6), v(7), v(8)]}, v("qqq"), v(900)]
    ways = [{(0, "l", 1): None}, {(0, "l", 3): None}, {(0, "l", 1): v(0)}, {(1,): v("a")}, {(2,): v(0)}, {(0, "l", 2): v(0), (2,): v(1)}]
    made = [simpler.made(row, way) for way in simpler.together(ways)]
    # the third and the last touch what one before them did; of the last, the rest may still count
    assert made[:2] == [[{"l": [v(5), v(0)]}, v("a"), v(0)], [{"l": [v(5), v(7)]}, v("a"), v(0)]]
    assert len(made) > 2 and row == [{"l": [v(5), v(6), v(7), v(8)]}, v("qqq"), v(900)]
    assert simpler.together(ways[:1]) == [] and simpler.together([]) == []


def test_items_that_are_alike_change_together():
    rows = simpler.rows([{"l": [v(3)] * 6}, v(3), v("x")], [{"l": []}, v(3), v("hello")])
    assert [{"l": [v(0)] * 6}, v(3), v("x")] in rows and [{"l": [v(3)] * 6}, v(3), v("hello")] in rows
    assert [{"l": [v(0), *[v(3)] * 5]}, v(3), v("x")] in rows


OLD = '''from typing import Literal


def total(prices: list[int], discount: int) -> int:
    return sum(prices) - discount


def widest(rows: list[dict[str, int]], name: str) -> int:
    return max((row.get(name, 0) for row in rows), default=0)


def label(kinds: list[Literal["basic", "premium"]], size: int, strict: bool, exact: bool) -> int:
    return size


def clean(words: list[str], sep: str, upper: bool) -> str:
    return sep.join(words)
'''
NEW = OLD.replace("    return sum(prices) - discount\n", '''    if len(prices) > 5:
        return sum(prices) - discount + 1
    return sum(prices) - discount
''').replace("    return max((", '''    if len(rows) == 2 and sum(map(len, rows)) == 3:
        return -1
    return max((''').replace("    return size\n", '''    if strict and not exact and len(kinds) == 1:
        return size + 1
    return size
''').replace("    return sep.join(words)\n", '''    if any(len(word) > 12 for word in words) and not upper:
        return ""
    return sep.join(words)
''')


def test_what_makes_no_difference_to_a_finding_is_left_out_of_its_input(make_repo):
    result = check(Options(path=str(make_repo({"cart.py": OLD}, {"cart.py": NEW})), python=sys.executable, mutants=False, jobs=1))
    shown = {f.function: f.call for f in result.findings}
    assert shown["cart.total"] == "total([0, 0, 0, 0, 0, 0], 3)", report.text(result)
    assert shown["cart.widest"] == "widest([{'a': 0, 'b': 0}, {'a': 0}], 'hello')", report.text(result)
    assert shown["cart.clean"] == "clean(['aaaaaaaaaaaaa'], 'hello', False)", report.text(result)  # its length is what counts
    # '' would be shorter, and no kind of label
    assert shown["cart.label"] == "label(['basic'], 3, True, False)", report.text(result)
    assert all(f.checked.startswith("fails on your code (2 fresh runs), passes on") for f in result.findings)


def test_a_crash_on_a_valid_input_is_shown_on_a_valid_input(make_repo):
    # version 0.2.0 showed label([''], 7, True, True), where "every argument matches the function's type hints"
    code = ("from typing import Literal\n\n\ndef label(kinds: list[Literal['basic', 'premium']], size: int, strict: bool, exact: bool) -> int:\n"
            "    if len(kinds) == 1 and size > 6:\n        return 100 // (size % 7)\n    return size\n")
    result = check(Options(path=str(make_repo({"readme.txt": "a shop\n"}, {"shop.py": code})), python=sys.executable, mutants=False, jobs=1,
                           examples=600))
    assert [(f.kind, f.call) for f in result.findings] == [("crash", "label(['basic'], 7, True, True)")], report.text(result)


def test_a_long_call_of_your_tests_is_made_shorter_and_a_short_one_stays_as_they_make_it(make_repo):
    # no type hints: the calls your tests make are the only inputs. total(4, 5, 6) is the reader's own, and total(0, 0, 0) is not
    old = "def total(*amounts, **rates):\n    return sum(amounts) * rates.get('rate', 1)\n"
    new = old.replace("rates.get('rate', 1)\n", "rates.get('rate', 1) + (len(amounts) > 2)\n")
    calls = {"short": "4, 5, 6", "long": ", ".join(str(n) for n in range(100, 140))}
    shown = {}
    for name, call in calls.items():
        tests = f"from money import total\n\n\ndef test_total():\n    amounts = [{call}]\n    assert total(*amounts) >= sum(amounts)\n"
        repo = make_repo({"money.py": old, "test_money.py": tests}, {"money.py": new}, name)
        found = check(Options(path=str(repo), python=sys.executable, mutants=False, jobs=1, examples=30)).findings
        shown[name] = [(f.kind, f.call) for f in found]
    assert shown == {"short": [("changed", "total(4, 5, 6)")], "long": [("changed", "total(0, 0, 0)")]}


def test_a_crash_in_a_change_that_was_asked_for_is_not_shown_on_what_was_asked_for(make_repo):
    # price(3, 1, True, False) is simpler, and returns another price than before: what the task asked for
    old = "def price(amount: int, percent: int, member: bool, gift: bool) -> int:\n    return amount\n"
    new = old.replace("    return amount\n", "    if member and not gift:\n        return amount - percent * amount // (percent - 7)\n    return amount\n")
    result = check(Options(path=str(make_repo({"shop.py": old}, {"shop.py": new})), python=sys.executable, mutants=False, jobs=1, examples=400,
                           intent="price takes a percentage off for members without a gift"))
    assert [(f.kind, f.call) for f in result.findings] == [("changed", "price(3, 7, True, False)")], report.text(result)
    assert result.findings[0].actual.startswith("raised ZeroDivisionError"), report.text(result)


def test_an_input_picked_for_a_number_of_the_intent_keeps_it(make_repo):
    old = "def price(amount: int, percent: int, member: bool, gift: bool) -> int:\n    return amount\n"
    new = old.replace("    return amount\n", "    return amount - percent if member and not gift and percent > 5 else amount\n")
    tests = "from shop import price\n\n\ndef test_price():\n    assert price(3, 1, False, False) == 3\n"
    more = "\n\ndef test_a_member_without_a_gift_pays_less():\n    assert price(3, 2, True, False) == 3\n"  # as before the change
    options = Options(path=str(make_repo({"shop.py": old, "test_shop.py": tests}, {"shop.py": new, "test_shop.py": tests + more})),
                      python=sys.executable, mutants=False, jobs=1, intent="price takes the percent off for a member, like 40 for 40%")
    result = check(options)
    # shown on the 40 the intent names, not on price(3, 6, True, False), the least input that shows the change
    assert [(f.kind, f.call) for f in result.findings] == [("cant-fail", "price(40, 6, True, False)")], report.text(result)
