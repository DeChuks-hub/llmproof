"""A function that gives something else for the same input each time, as it reads the clock, makes an id or draws at random, is compared but
for the part that varies."""

import dataclasses
import datetime
import sys
import uuid

import pytest

from llmproof import _harness as h
from llmproof import engine, render, report, varying
from llmproof import outcomes as oc
from llmproof.engine import Options, check

TIMES = [datetime.datetime(2026, 12, 25, 2, 40, 7, 104233), datetime.datetime(2026, 12, 25, 2, 40, 9, 871205)]
IDS = [uuid.UUID("3f2b8c1d-9a4e-4d1f-8b6a-0c5e7d9f1a2b"), uuid.UUID("b07e4d92-1c3f-4a8b-9e5d-6f2a1b8c0d3e")]


def gave(value, *left) -> dict:
    """The outcome of a call that gave this back, and left its arguments so."""
    return {"k": "ok", "r": h.canon(value), **({"m": {str(at): h.canon(one) for at, one in enumerate(left)}} if left else {})}


def ways(*likes) -> list[str]:
    found = varying.places([[*map(gave, group)] for group in likes])
    return sorted(".".join(step.strip('{}"').replace('v": "', "") for step in way) for way in found)


@pytest.mark.parametrize("likes, found", [
    ([({"name": "a", "at": 1.5}, {"name": "a", "at": 2.5})], ["r.at"]),
    ([({"name": "a", "at": 1.5}, {"name": "a", "at": 1.5}), ({"name": "b", "at": 1.5}, {"name": "b", "at": 2.5})], ["r.at"]),
    ([((1, "a"), (2, "a"))], ["r.0"]),
    ([([{"id": 1, "n": 1}, {"id": 2, "n": 2}], [{"id": 3, "n": 1}, {"id": 4, "n": 2}])], ["r.*.id"]),
    ([([1, 2, 3], [3, 1, 2])], ["r"]),
    ([([1, 2], [1, 2, 3])], ["r"]),
    ([({"a": 1}, {"b": 1})], ["r"]),
    ([({1, 2}, {1, 3})], ["r"]),
    ([({"a": {"b": 1}}, {"a": {"b": 2}}), ({"a": 1}, {"a": 2})], ["r.a"]),
    ([("a", "a")], []),
])
def test_the_places_at_which_like_calls_differ_are_found(likes, found):
    assert ways(*likes) == found


def test_so_are_those_in_an_argument_and_in_an_object_of_yours():
    class Note:
        def __init__(self, text, at):
            self.text, self.at = text, at

    likes = [[gave(None, [1, at]) for at in (3, 4)], [gave(Note("a", at), [1, 2]) for at in (3, 4)]]
    assert {*varying.places(likes)} == {("m0", "*"), ("r", "vars", '{"v": "at"}')}


def test_calls_that_do_not_even_end_alike_say_nothing():
    assert varying.places([[gave(1), {"k": "raise", "x": ["builtins", "ValueError"]}]]) is None
    assert varying.places([[gave(1, [1]), gave(1)]]) is None


def alike(*values) -> dict:
    """What is put in the stead of the first of these values, which like calls gave."""
    likes = [gave(value) for value in values]
    return varying.masked(likes[0], varying.places([likes]))["r"]


def test_what_each_call_has_alike_there_is_kept():
    assert alike(*TIMES) == {"~": {"type": "dt"}}
    assert alike(1.5, 2.5) == {"~": {"type": "f"}} and alike(1, 25) == {"~": {"type": "int"}} and alike(1, "a") == {"~": {}}
    at = alike(*(time.isoformat() for time in TIMES))["~"]
    assert (at["type"], at["len"], at["digits"]) == ("str", 26, "9999-99-99T99:99:99.999999")
    made = alike(*map(str, IDS))["~"]
    assert "digits" not in made and made["hex"] == "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" and made["len"] == 36
    assert alike("QXZRPA", "MWKDUV")["~"]["capitals"] == "XXXXXX" and "hex" not in alike("QXZRPA", "MWKDUV")["~"]
    shuffled = alike([3, 1, 2], [2, 3, 1])["~"]
    assert shuffled == {"type": "l", "len": 3, "items": ['{"v": 1}', '{"v": 2}', '{"v": 3}']}
    assert alike([1, 2], [3, 4, 5]) == {"~": {"type": "l"}}


def test_what_is_put_aside_leaves_the_rest_to_be_compared():
    likes = [[gave({"id": str(one), "item": "pen", "count": 3}, ["pen"]) for one in IDS]]
    places = varying.places(likes)
    one, other = (varying.masked(outcome, places) for outcome in likes[0])
    assert one == other
    assert one["r"]["d"][0] == [{"v": "count"}, {"v": 3}] and "~" in one["r"]["d"][1][1] and one["m"] == {"0": {"l": [{"v": "pen"}]}}
    changed = varying.masked(gave({"id": str(IDS[0]), "item": "pen", "count": 1}, ["pen"]), places)
    assert changed["r"] != one["r"]


def test_a_place_that_an_outcome_does_not_have_makes_no_difference_to_it():
    places = varying.places([[gave({"id": 1}), gave({"id": 2})]])
    for value in (None, [1], {"other": 1}, "text"):
        assert varying.masked(gave(value), places) == gave(value)
    assert varying.masked({"k": "timeout"}, places) == {"k": "timeout"}


@pytest.mark.parametrize("was, now, say", [
    ([str(IDS[0]), str(IDS[1])], [IDS[0].hex, IDS[1].hex], "len"),
    ([time.isoformat() for time in TIMES], [time.isoformat(sep=" ") for time in TIMES], "digits"),
    ([1, 2], ["1", "2"], "type"),
    ([[1, 2, 3], [3, 2, 1]], [[1, 2, 2], [2, 1, 2]], "items"),
    (["ABCDEF", "QXZRPA"], ["ABCDE", "QXZRP"], "len"),
])
def test_what_the_change_made_otherwise_of_such_a_place_is_told(was, now, say):
    places = varying.places([[gave({"it": value}) for value in values] for values in (was, now)])
    a, b = (varying.masked(gave({"it": values[0]}), places)["r"] for values in (was, now))
    then, new = varying.told_apart(a, b)
    assert "say" not in str(a) and [one["d"][0][1]["~"]["say"] for one in (then, new)] == [say, say]


def test_what_did_not_change_is_not():
    places = varying.places([[gave({"it": value, "n": 1}) for value in IDS]])
    a, b = varying.masked(gave({"it": IDS[0], "n": 1}), places)["r"], varying.masked(gave({"it": IDS[1], "n": 2}), places)["r"]
    assert varying.told_apart(a, b) == (a, b)


def test_a_function_that_gives_nothing_but_chance_says_nothing():
    def said(*values) -> bool:
        return varying.says(varying.masked(gave(*values[:1]), varying.places([[*map(gave, values)]])))

    assert not said(1.5, 2.5) and not said(TIMES[0], TIMES[1])
    assert said("QXZRPA", "MWKDUV") and said({"id": 1, "n": 1}, {"id": 2, "n": 1}) and said([1, 2], [2, 1])


def test_a_place_is_named_as_code_would_write_it():
    names = ["order", "at"]
    assert varying.said(("r",), names) == "result" and varying.said(("m1", "2"), names) == "at[2]"
    assert varying.said(("r", "*", '{"v": "id"}'), names) == "result[...]['id']"
    assert varying.said(("r", "vars", '{"v": "id"}', "made"), names) == "result.id.made"


# --------------------------------------------------------- as a test, and in words

META = {"module": "shop", "qualname": "order", "kind": "function", "params": [], "awaits": ""}


def pair(was, now) -> tuple[dict, dict]:
    """The outcomes of the old and of the new version, each given two results of like calls, with what differs between those put aside."""
    places = varying.places([[*map(gave, was)], [*map(gave, now)]])
    then, new = (varying.masked(gave(values[0]), places) for values in (was, now))
    return then, new


def proof(was, now) -> list[str]:
    """The lines of the test that proves the change, which must hold on each result of the old version and fail on each of the new one."""
    then, new = pair(was, now)
    assert oc.same_outcome(then, new) is False
    lines, _ = render.body(META, [], then, render.Imports(), engine._arg_changes(then, new))
    return lines


def order(made, item="pen", count=3) -> dict:
    return {"id": made, "item": item, "count": count}


@pytest.mark.parametrize("was, now, lines", [
    ([order(str(one)) for one in IDS], [order(str(one), count=1) for one in IDS],
     ["assert order()['count'] == 3"]),
    ([order(str(one)) for one in IDS], [order(one.hex) for one in IDS], ["assert len(order()['id']) == 36"]),
    ([order(time.isoformat()) for time in TIMES], [order(time.isoformat(sep=" ")) for time in TIMES],
     ["assert re.sub('[0-9]', '9', order()['id']) == '9999-99-99T99:99:99.999999'"]),
    (["QXZRPA", "MWKDUV"], ["QXZRP", "MWKDU"], ["assert len(order()) == 6"]),
    ([[2, 10, 1], [10, 1, 2]], [[2, 10], [10, 2]], ["assert len(order()) == 3"]),
    ([[2, 10, 1], [10, 1, 2]], [[2, 10, 3], [10, 3, 2]], ["assert sorted(order()) == [1, 2, 10]"]),
    ([(1.5, "a"), (2.5, "a")], [(1.5, "b"), (2.5, "b")], ["assert order()[1] == 'a'"]),
    ([order(1), order(2)], [order("1"), order("2")], ["assert type(order()['id']).__name__ == 'int'"]),
    ([order(TIMES[0]), order(TIMES[1])], [order(TIMES[0].date()), order(TIMES[1].date())], ["assert type(order()['id']).__name__ == 'datetime'"]),
    ([{"a": str(one), "b": one.hex} for one in IDS], [{"a": one.hex, "b": str(one)} for one in IDS],
     ["result = order()", "assert len(result['a']) == 36", "assert len(result['b']) == 32"]),
    ([order(None), order(1)], [order(None, "ink"), order(1, "ink")], ["assert order()['item'] == 'pen'"]),
    ([[order(1), order(2)], [order(3), order(4)]], [[order(1)], [order(3)]],
     ["assert order() == [{'count': 3, 'id': unittest.mock.ANY, 'item': 'pen'}, {'count': 3, 'id': unittest.mock.ANY, 'item': 'pen'}]"]),
])
def test_the_proof_asserts_what_does_not_vary(was, now, lines):
    assert proof(was, now) == lines


def test_an_object_of_yours_is_asserted_by_its_attributes():
    @dataclasses.dataclass
    class Order:
        id: str
        item: str

    assert proof([Order(str(one), "pen") for one in IDS], [Order(str(one), "ink") for one in IDS]) == ["assert order().item == 'pen'"]
    assert proof([Order(str(one), "pen") for one in IDS], [Order(one.hex, "pen") for one in IDS]) == ["assert len(order().id) == 36"]


def test_where_the_other_version_raises_the_rest_is_asserted_beside_something_that_equals_any_value():
    raised = {"k": "raise", "x": ["builtins", "KeyError"], "msg": "'id'"}

    def lines(*values) -> list[str]:
        then, _ = pair(values, values)
        return render.body(META, [], then, render.Imports(), engine._arg_changes(then, raised))[0]

    assert lines(*(order(str(one)) for one in IDS)) == ["assert order() == {'count': 3, 'id': unittest.mock.ANY, 'item': 'pen'}"]
    assert lines(1.5, 2.5) == ["order()"]  # nothing of it is alike: that it returns is what the other doesn't do


def test_what_no_test_can_say_is_not_written():
    then, new = pair([[{"a": 1}, {"b": 2}], [{"b": 2}, {"a": 1}]], [[{"a": 1}, {"b": 3}], [{"b": 3}, {"a": 1}]])
    assert oc.same_outcome(then, new) is False
    with pytest.raises(render.NotRenderable):
        render.body(META, [], then, render.Imports(), engine._arg_changes(then, new))


def test_two_numbers_drawn_at_random_are_the_same_whatever_they_are():
    assert oc.same_outcome(*pair([1.5, 2.5], [3.5, 4.5])) is True


@pytest.mark.parametrize("was, now, before, after", [
    ([order(str(one)) for one in IDS], [order(str(one), count=1) for one in IDS], "{'count': 3, 'id': …, 'item': 'pen'}", "{'count': 1, 'id': …, 'item': 'pen'}"),
    (["QXZRPA", "MWKDUV"], ["QXZRP", "MWKDU"], "<a text of 6 characters, like 'XXXXXX'>", "<a text of 5 characters, like 'XXXXX'>"),
    ([f"{'x' * 40}{n}" for n in (1, 2)], ["x1", "x2"], "<a text of 41 characters>", "<a text of 2 characters, like 'x9'>"),  # a long one by its length alone
    ([[2, 1], [1, 2]], [[2], [1]], "<a list of 2 items>", "<a list of 1 item>"),
    ([[2, 1], [1, 2]], [[3, 1], [1, 3]], "<1, 2 in any order>", "<1, 3 in any order>"),
    ([time.isoformat() for time in TIMES], [time.isoformat(sep=" ") for time in TIMES],
     "<a text like '9999-99-99T99:99:99.999999'>", "<a text like '9999-99-99 99:99:99.999999'>"),
    ([1, 2], ["1", "2"], "<an int>", "<a text>"),
])
def test_it_is_said_in_words(was, now, before, after):
    then, new = pair(was, now)
    assert engine._describe_pair(then, new) == (f"returned {before}", f"returned {after}")


def test_a_value_that_varies_is_the_same_as_another_like_it():
    one, other = pair([order(str(one)) for one in IDS], [order(str(one)) for one in reversed(IDS)])
    assert oc.same_outcome(one, other) is True
    assert oc.same_value(one["r"], h.canon(order(str(IDS[0]))))  # and as one that looks like it, where only one version's varies
    assert not oc.same_value(one["r"], h.canon(order("A-1")))
    assert not oc.same_value(h.canon(order("A-1")), one["r"])


# --------------------------------------------------------- whole checks

ORDER = '''import random
import string
import time
import uuid


def order(item: str, count: int) -> dict:
    return {"id": str(uuid.uuid4()), "item": item.strip(), "count": count, "at": time.time()}


def winners(names: list[str], count: int) -> list[str]:
    return sorted(random.sample(names, min(count, len(names))))


def code(length: int) -> str:
    return "".join(random.choice(string.ascii_uppercase) for _ in range(min(length, 20)))
'''


def _check(repo, **extra):
    return check(Options(path=str(repo), python=sys.executable, jobs=2, mutants=False, **extra))


@pytest.mark.parametrize("was, becomes, call, asserted", [
    ('"count": count,', '"count": 1,', "order(", "['count'] == "),
    ("str(uuid.uuid4())", "uuid.uuid4().hex", "order(", "assert len(order("),
    ('"at": time.time()', '"at": int(time.time())', "order(", "assert type(order("),
    ("random.sample(names, min(count, len(names)))", "random.sample(names, max(0, min(count, len(names)) - 1))", "winners(", "assert "),
    ("range(min(length, 20))", "range(min(length, 20) - 1)", "code(", "assert len(code("),
], ids=["what stays beside it", "another kind of id", "another type", "one name less", "a letter less"])
def test_a_change_beside_what_varies_is_proven(make_repo, was, becomes, call, asserted):
    # Such a function was left out, as it "gives different results for the same input (randomness, the clock, or shared state)".
    result = _check(make_repo({"shop.py": ORDER}, {"shop.py": ORDER.replace(was, becomes)}))
    assert [f.kind for f in result.findings] == ["changed"], report.text(result)
    finding = result.findings[0]
    assert call in finding.call and asserted in finding.test_source, finding.test_source
    assert any("from one call to the next (the clock, a made-up id or chance)" in said for _, said in finding.facts), finding.facts


@pytest.mark.parametrize("was, becomes", [
    ('return {"id": str(uuid.uuid4()), "item": item.strip(),', 'name = item.strip()\n    return {"id": f"{uuid.uuid4()}", "item": name,'),
    ('"".join(random.choice(string.ascii_uppercase) for _ in range(min(length, 20)))', '"".join(random.choices(string.ascii_uppercase, k=max(0, min(length, 20))))'),
    ('return {"id": str(uuid.uuid4()),', 'print("an order of", item)\n    return {"id": str(uuid.uuid4()),'),
], ids=["an id", "a code", "a line printed on the way"])
def test_the_same_made_another_way_is_held_and_a_note_says_what_was_compared(make_repo, was, becomes):
    result = _check(make_repo({"shop.py": ORDER}, {"shop.py": ORDER.replace(was, becomes)}))
    assert result.findings == [] and result.stats.functions == 1, report.text(result)
    assert any("so only what stays the same of it was compared" in note for note in result.notes), result.notes


def test_a_function_that_gives_nothing_but_chance_is_still_left_out(make_repo):
    was = "import random\n\n\ndef draw(size: int) -> float:\n    return random.random() * size\n"
    result = _check(make_repo({"shop.py": was}, {"shop.py": was.replace("* size", "* size * 2")}))
    assert result.findings == [] and result.stats.functions == 0, report.text(result)
    assert any("gives different results for the same input" in note for note in result.notes), result.notes


def test_a_new_function_that_makes_an_id_and_crashes_is_proven(make_repo):
    now = ORDER + '\n\ndef receipt(items: list[int]) -> dict:\n    return {"id": uuid.uuid4().hex, "mean": sum(items) / len(items)}\n'
    result = _check(make_repo({"shop.py": ORDER}, {"shop.py": now}))
    assert [(f.kind, f.call) for f in result.findings] == [("crash", "receipt([])")], report.text(result)
