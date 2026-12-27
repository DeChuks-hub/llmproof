"""What an error holds for the code that catches it: a status, a code, the name of a field. And what of it is only words.

Found on 26 December 2026. An error counted by its class alone: ``raise ApiError(404, "no such item")`` that became ``ApiError(400, ...)``
was held, and so were 5 of 9 breaks of the kind in Python, and all 5 in JavaScript, with no word of it.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from llmproof import _harness as h
from llmproof import engine, jsapart, jsengine, render, report, varying
from llmproof import outcomes as oc
from llmproof.engine import Options, check
from test_objects import loaded

V1, V2, V3 = {"v": 1}, {"v": 2}, {"v": 3}
WORDS = {"~": {"type": "str"}}  # a text for a reader, which no code goes by


def values(*held) -> dict:
    return {"l": [*held]}


def error(cls: str = "Refused", **held) -> dict:
    return {"k": "raise", "x": ["shop", cls], "msg": "no", "e": {"o": ["shop", cls, {"d": [[{"v": name}, value] for name, value in sorted(held.items())]}]}}


# ---------------------------------------------------------------- what is recorded

GOODS = '''import errno
import json
from dataclasses import dataclass


class ApiError(Exception):
    def __init__(self, status, message, details=None):
        super().__init__(message)
        self.status, self.message, self.details = status, message, details
        self._seen = 0

    def again(self):
        return self.status >= 500


class Refused(Exception):
    pass


@dataclass
class Late(Exception):
    days: int
    code: str = "late"


def gone(n):
    raise ApiError(404, "gone")


def wrong(n):
    raise ApiError(400, "no good", {"name": ["is empty", "required"]})


def refused(n):
    raise Refused(403, "not yours")


def late(n):
    raise Late(n)


def looked(n):
    return {}[n]


def read(n):
    return json.loads("{")


def written(n):
    raise json.JSONDecodeError("no good", "{}", n)


def full(n):
    raise OSError(errno.ENOSPC, "no room")


def wrapped(n):
    error = ApiError(n, "no good")
    error.cause, error.names, error.late = ValueError("a b"), ("a", "b c"), Late(n)
    raise error


def unreadable(n):
    class Odd(Refused):
        __slots__ = ("size",)
    Odd.size = property(lambda self: self.missing)
    raise Odd()
'''


@pytest.mark.parametrize("name, holds", [
    ("gone", {"status": {"v": 404}, "message": WORDS, "details": {"v": None}}),  # one word, under a name that says it is for a reader
    ("wrong", {"status": {"v": 400}, "message": WORDS, "details": {"d": [[{"v": "name"}, values(WORDS, {"v": "required"})]]}}),
    ("refused", {"args": {"t": [{"v": 403}, WORDS]}}),
    ("late", {"days": V3, "code": {"v": "late"}}),
    ("looked", {}),
    ("read", None),  # where in a text json gives up is json's affair
    ("written", {"msg": WORDS, "doc": {"v": "{}"}, "pos": V3, "lineno": V1, "colno": {"v": 4}}),
    ("full", {"errno": {"v": 28}}),
    ("wrapped", {"status": V3, "message": WORDS, "details": {"v": None}, "cause": {"exc": ["builtins", "ValueError", ""]},
                 "names": {"t": [{"v": "a"}, WORDS]}, "late": {"dc": ["goods", "Late", {"days": V3, "code": {"v": "late"}}]}}),
])
def test_what_an_error_holds_is_recorded_and_its_words_are_put_aside(tmp_path, name, holds):
    with loaded(tmp_path / "goods", GOODS) as goods:
        with pytest.raises(Exception) as caught:
            getattr(goods, name)(3)
        held = h._raised(caught.value).get("e")
    assert (None if held is None else oc.attributes(held)) == holds


def test_an_error_that_says_something_else_each_time_is_no_steady_result():
    assert h.same(error(status=V1), error(status=V1)) and not h.same(error(status=V1), error(status=V2))
    assert not h.same(error(status=V1), {"k": "raise", "x": ["shop", "Refused"], "msg": "no"})


# ---------------------------------------------------------------- what counts as a change

@pytest.mark.parametrize("was, now, same", [
    (error(status=V1), error(status=V1), True),
    (error(status=V1), error(status=V2), False),
    (error(status=V1), error(), False),
    (error(status=V1), error(status=V1, code=V2), True),  # one more breaks nothing that was there
    (error(message=WORDS), error(message=WORDS), True),
    (error(code=WORDS), error(code={"v": "late"}), True),  # words in one of them
    (error(code={"v": "late"}), error(code=WORDS), True),
    (error(code={"v": "late"}), error(code={"v": "gone"}), False),
    (error(code=WORDS), error(code={"v": None}), False),
    (error(problems=values(WORDS)), error(problems=values(WORDS)), True),
    (error(problems=values(WORDS)), error(problems=values(WORDS, WORDS)), False),
    (error(status=V1), {"k": "raise", "x": ["shop", "Refused"], "msg": "no"}, True),  # one that a library raises now
    (error(status=V1), error("Late", status=V1), False),
])
def test_an_error_is_the_same_where_whoever_catches_it_finds_the_same(was, now, same):
    assert oc.same_outcome(was, now) is same


# ---------------------------------------------------------------- the test and the report

META = {"module": "shop", "qualname": "find", "kind": "function", "params": [{"name": "name", "kind": "POSITIONAL_OR_KEYWORD", "default": None}], "awaits": ""}
CAUGHT = ["with pytest.raises(Refused) as caught:", "    find('a')"]


@pytest.mark.parametrize("was, now, lines, before, after", [
    (error(status=V1), error(status=V2), ["assert caught.value.status == 1"], ", with status as 1", ", with status as 2"),
    (error(status=V1), error(), ["assert caught.value.status == 1"], ", with status as 1", ", with no status"),
    (error(code=V1, status=V1), error(code=V2, status=V2), ["result = caught.value", "assert result.code == 1", "assert result.status == 1"],
     ", with code as 1 and status as 1", ", with code as 2 and status as 2"),
    (error(message=WORDS, status=V1), error(message=WORDS, status=V2), ["assert caught.value.status == 1"], ", with status as 1", ", with status as 2"),
    (error(details={"d": [[{"v": "name"}, V1]]}), error(details={"d": [[{"v": "name"}, V2]]}), ["assert caught.value.details == {'name': 1}"],
     ", with details as {'name': 1}", ", with details as {'name': 2}"),
])
def test_a_proof_asserts_what_the_error_held_and_a_report_says_it(was, now, lines, before, after):
    imp = render.Imports()
    assert render.body(META, [{"v": "a"}], was, imp, engine._arg_changes(was, now))[0] == [*CAUGHT, *lines]
    assert engine._describe_pair(was, now) == (f"raised shop.Refused: no{before}", f"raised shop.Refused: no{after}")


def test_two_errors_of_a_kind_are_only_expected():
    imp = render.Imports()
    assert engine._arg_changes(error(status=V1), error(status=V1)) is None
    assert render.body(META, [{"v": "a"}], error(status=V1), imp, None)[0] == ["with pytest.raises(Refused):", "    find('a')"]
    assert engine._describe_pair(error(status=V1), error("Late", status=V2)) == ("raised shop.Refused: no", "raised shop.Late: no")


FIND = '''class Refused(Exception):
    def __init__(self, status, problems):
        super().__init__("no")
        self.status, self.problems = status, problems


def find(name):
    raise Refused(404, ["is empty"])
'''


@pytest.mark.parametrize("becomes, now", [
    (FIND, None),
    (FIND.replace("404", "400"), error(status={"v": 400}, problems=values(WORDS))),
    (FIND.replace('["is empty"]', '["is empty", "is short"]'), error(status={"v": 404}, problems=values(WORDS, WORDS))),
    (FIND.replace("self.status, self.problems = status, problems", "self.problems = problems"), error(problems=values(WORDS))),
])
def test_the_proof_passes_on_the_old_code_and_fails_on_the_new(tmp_path, becomes, now):
    was, imp = error(status={"v": 404}, problems=values(WORDS)), render.Imports()
    lines, _ = render.body(META, [{"v": "a"}], was, imp, engine._arg_changes(was, now or error(status=V1, problems=values(WORDS))))
    (tmp_path / "shop.py").write_bytes(becomes.encode())
    (tmp_path / "test_it.py").write_bytes(render.module_text(["doc"], "test_it", lines, imp).encode())
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-W", "error"], cwd=tmp_path, capture_output=True, text=True)
    assert run.returncode == (0 if now is None else 1), run.stdout


# ---------------------------------------------------------------- an error that a call makes, or gives back

def made(said: str = "no", **held) -> dict:
    return {"exc": ["shop", "Refused", said, {"d": [[{"v": name}, value] for name, value in held.items()]}]}


@pytest.mark.parametrize("was, now, same", [
    (made(status=V1), made(status=V1), True),
    (made(status=V1), made(status=V2), False),
    (made(status=V1), made(), False),
    (made(), made(status=V1), True),
    (made(status=V1), made("none", status=V1), False),
    ({"exc": ["builtins", "ValueError", "no"]}, {"exc": ["builtins", "ValueError", "no"]}, True),
])
def test_an_error_object_counts_by_its_text_and_by_what_it_holds(was, now, same):
    assert oc.same_value(was, now) is same


def test_it_is_asserted_where_the_two_differ_and_said_so():
    was, now, imp = {"k": "ok", "r": made(status=V1)}, {"k": "ok", "r": made(status=V2)}, render.Imports()
    assert render.body(META, [{"v": "a"}], was, imp, engine._arg_changes(was, now))[0] == ["assert find('a').status == 1"]
    assert engine._describe_pair(was, now) == ("returned Refused('no') with status as 1", "returned Refused('no') with status as 2")
    assert engine._describe_pair(was, {"k": "ok", "r": made("none", status=V1)}) == ("returned Refused('no')", "returned Refused('none')")


def test_what_it_keeps_to_itself_is_put_aside_like_any_objects():
    was, now = ({"k": "ok", "r": made(_seen=value)} for value in (V1, V2))
    assert not oc.same_outcome(was, now) and oc.only_inside(was, now, True, lambda module: module == "shop")
    assert not oc.only_inside(was, now, True, lambda module: False)


def test_one_of_yours_is_recorded_by_what_it_holds_and_pythons_own_by_its_text(tmp_path):
    with loaded(tmp_path / "goods", GOODS) as goods:
        assert h.canon(goods.Refused("no")) == {"exc": ["goods", "Refused", "no", {"d": []}]}
        assert oc.attributes(h.canon(goods.ApiError(404, "gone")))["status"] == {"v": 404}
        assert h.canon(ValueError("no")) == {"exc": ["builtins", "ValueError", "no"]}


# ---------------------------------------------------------------- an id in an error

def test_an_id_that_an_error_makes_up_is_put_aside_and_the_rest_of_it_compared():
    calls = [error(status=V1, id={"v": text}) for text in ("a1", "b2", "c3", "d4")]
    places = varying.places([calls])
    assert places is not None and [varying.said(way, ["name"]) for way in places] == ["error.id"]
    first = varying.masked(calls[0], places)
    assert oc.same_outcome(first, varying.masked(error(status=V1, id={"v": "e5"}), places))
    assert not oc.same_outcome(first, varying.masked(error(status=V2, id={"v": "e5"}), places))


# ---------------------------------------------------------------- whole checks

SHOP = '''class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class Invalid(ValueError):
    def __init__(self, field: str, message: str):
        super().__init__(f"{field}: {message}")
        self.field = field


class Problems(Exception):
    def __init__(self, problems):
        super().__init__(f"{len(problems)} problems")
        self.problems = problems


def find(items: dict[str, int], name: str) -> int:
    if name not in items:
        raise ApiError(404, "no such item")
    return items[name]


def checked(name: str, age: int) -> dict:
    if not name:
        raise Invalid("name", "is empty")
    if age < 0:
        raise Invalid("age", "is negative")
    return {"name": name, "age": age}


def validated(ages: list[int]) -> list[int]:
    problems = [f"{age} is negative" for age in ages if age < 0]
    if problems:
        raise Problems(problems)
    return ages
'''


def _checked(make_repo, was: str, becomes: str):
    assert SHOP.count(was) == 1
    repo = make_repo({"shop.py": SHOP}, {"shop.py": SHOP.replace(was, becomes)})
    return check(Options(path=str(repo), python=sys.executable, jobs=2, mutants=False))


@pytest.mark.parametrize("was, becomes, call, before, after, asserted", [
    ("ApiError(404", "ApiError(400", "find({", "with status as 404", "with status as 400", "assert caught.value.status == 404"),
    ('Invalid("age"', 'Invalid("name"', "checked('hello', -", "with field as 'age'", "with field as 'name'", "assert caught.value.field == 'age'"),
    ("        self.status = status\n", "", "ApiError(", "with status as 3", "with no status", ".status == 3"),
])
def test_an_error_that_says_something_else_is_proven(make_repo, was, becomes, call, before, after, asserted):
    result = _checked(make_repo, was, becomes)
    assert result.verdict == "proven", report.text(result)
    finding = next(one for one in result.findings if one.call.startswith(call))
    facts = dict(tuple(fact) for fact in finding.facts)
    assert before in facts["before"] and after in facts["now"] and asserted in finding.test_source, (facts, finding.test_source)


@pytest.mark.parametrize("was, becomes", [
    ('"no such item"', 'f"no item is called {name}"'),
    ('"is negative"', '"must be 0 or more"'),
    ("        self.status = status\n", "        self.status = status\n        self.at = message[:2]\n"),
    ("        self.status = status\n", "        self.status = status\n        self._seen = 1\n"),
    ('f"{age} is negative"', 'f"{age} is less than 0"'),
])
def test_an_error_in_other_words_or_with_more_in_it_is_held(make_repo, was, becomes):
    result = _checked(make_repo, was, becomes)
    assert result.verdict == "held" and result.stats.functions, report.text(result)


# ---------------------------------------------------------------- JavaScript and TypeScript

SAID = {"said": 1}  # a text for a reader


def thrown(name: str = "ApiError", **held) -> dict:
    return {"k": "raise", "x": [name], "msg": "no", "deliberate": True, "e": {"inst": [name, [[*pair] for pair in held.items()], []]}}


def threw(value) -> dict:
    return {"k": "raise", "x": [type(value).__name__], "msg": str(value), "e": {"v": value}}


@pytest.mark.parametrize("was, now, same", [
    (thrown(status=V1), thrown(status=V1), True),
    (thrown(status=V1), thrown(status=V2), False),
    (thrown(status=V1), thrown(), False),
    (thrown(status=V1), thrown(status=V1, code=V2), True),
    (thrown(code=SAID), thrown(code={"v": "late"}), True),
    (thrown(code=SAID), thrown(code={"v": None}), False),
    (thrown(problems={"a": [SAID]}), thrown(problems={"a": [SAID, SAID]}), False),
    (thrown(_seen=V1), thrown(_seen=V2), True),
    (thrown(status=V1), {"k": "raise", "x": ["ApiError"], "msg": "no"}, True),
    (threw(1), threw(2), False),
])
def test_in_javascript_too_an_error_is_the_same_where_whoever_catches_it_finds_the_same(was, now, same):
    assert jsengine.same_outcome(was, now) is same


@pytest.mark.parametrize("was, now, shape, before, after", [
    (thrown(status=V1), thrown(status=V1), ', { name: "ApiError" }', "", ""),
    (thrown(status=V1), thrown(status=V2), ', { name: "ApiError", status: 1 }', ", with status 1", ", with status 2"),
    (thrown(**{"retry-after": V1}), thrown(), ', { name: "ApiError", "retry-after": 1 }', ', with ["retry-after"] 1', ', with ["retry-after"] undefined'),
    (thrown("Refused", status=V1), thrown("Refused", status=V2), ", { status: 1 }", ", with status 1", ", with status 2"),
    (thrown(details={"o": [["field", {"v": "age"}], ["why", SAID]]}), thrown(details={"o": [["field", {"v": "name"}], ["why", SAID]]}),
     ', (error) => { assert.equal(error.name, "ApiError"); assert.deepStrictEqual(error.details.field, "age"); return true; }',
     ', with details.field "age"', ', with details.field "name"'),
    (thrown(problems={"a": [SAID]}), thrown(problems={"a": [SAID, SAID]}),
     ', (error) => { assert.equal(error.name, "ApiError"); assert.deepStrictEqual(error.problems.length, 1); return true; }',
     ", with problems.length 1", ", with problems.length 2"),
    (threw("late"), threw("gone"), ', (error) => { assert.deepStrictEqual(error, "late"); return true; }', "", ""),
])
def test_a_javascript_test_expects_what_the_error_held_and_a_report_says_it(was, now, shape, before, after):
    found = jsapart.errors_apart(was, now)
    assert jsapart.thrown(was["x"][0], found) == shape and jsapart.holding(found) == (before, after)


def test_where_nothing_that_differs_can_be_written_there_is_no_javascript_test():
    found = jsapart.errors_apart(thrown(code=SAID), thrown(code={"v": None}))
    with pytest.raises(jsapart.NotRenderable):
        jsapart.thrown("ApiError", found)
    assert jsapart.holding(found) == (", with code a text", ", with code null")


def kept(said: str = "no", name: str = "ApiError", **held) -> dict:
    """An error that a call makes, or gives back."""
    return {"err": [name, said, *([{"inst": [name, [[*pair] for pair in held.items()], []]}] if held else [])]}


@pytest.mark.parametrize("was, now, same", [
    (kept(status=V1), kept(status=V1), True),
    (kept(status=V1), kept(status=V2), False),
    (kept(status=V1), kept(), False),
    (kept(), kept(status=V1), True),
    (kept(status=V1), kept(status=V1, code=V2), True),
    (kept(status=V1), kept("none", status=V1), False),
    (kept(_seen=V1), kept(_seen=V2), True),
    ({"a": [kept(status=V1)]}, {"a": [kept(status=V2)]}, False),
])
def test_a_javascript_error_object_counts_by_its_message_and_by_what_it_holds(was, now, same):
    assert jsapart.same_value(jsapart.canon(was), jsapart.canon(now)) is same


@pytest.mark.parametrize("was, now, reads, before, after", [
    (kept(status=V1), kept(status=V2), [("result.status", V1)], "an ApiError with status 1", "an ApiError with status 2"),
    (kept(status=V1), kept(), [("result.status", V1)], "an ApiError with status 1", "an ApiError with status undefined"),
    (kept(status=V1), kept("none", status=V2), [("result.message", {"v": "no"})], 'an ApiError with message "no"', 'an ApiError with message "none"'),
    ({"a": [kept(status=V1)]}, {"a": [kept(status=V2)]}, [("result[0].status", V1)], "an array with [0].status 1", "an array with [0].status 2"),
])
def test_it_is_read_where_the_two_differ_and_said_so(was, now, reads, before, after):
    assert [(place.read("result"), place.mine) for place in jsapart.shown(was, now)] == reads
    assert jsapart.said(was, now) == (before, after)


API = '''export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

export function find(items: Record<string, number>, name: string): number {
  if (!(name in items)) throw new ApiError(404, 'no such item');
  return items[name];
}

export function opened(name: string): string {
  if (!name) throw Object.assign(new Error(`none ${Math.random()}`), { code: 'ENOENT', id: Math.random() });
  return name;
}

export function torn(name: string): string {
  const closed = { enumerable: true, get() { throw new Error('closed'); } };
  if (!name) throw Object.defineProperty(Object.assign(new Error('no name'), { code: 'EMPTY' }), 'stream', closed);
  return name;
}

export function checked(age: number): number {
  if (age < 0) throw { field: 'age', reason: 'is negative' };
  return age;
}
'''


def _checked_js(make_repo, was: str, becomes: str):
    assert API.count(was) == 1
    package = {"package.json": '{"name": "shop", "type": "module"}\n'}
    repo = make_repo({**package, "src/shop.ts": API}, {**package, "src/shop.ts": API.replace(was, becomes)})
    return check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False))


@pytest.mark.parametrize("was, becomes, call, before, after, asserted", [
    ("404", "400", "find({", "with status 404", "with status 400", '{ name: "ApiError", status: 404 }'),
    ("    this.status = status;\n", "", "new ApiError(", "an ApiError with status 1", "an ApiError with status undefined", "assert.deepStrictEqual(result.status, 1)"),
    ("'ENOENT'", "'EACCES'", 'opened("")', 'with code "ENOENT"', 'with code "EACCES"', '{ name: "Error", code: "ENOENT" }'),
    ("'EMPTY'", "'NONE'", 'torn("")', 'with code "EMPTY"', 'with code "NONE"', '{ name: "Error", code: "EMPTY" }'),
    ("field: 'age'", "field: 'name'", "checked(-", 'threw an object, with field "age"', 'threw an object, with field "name"', '{ field: "age" }'),
])
def test_a_javascript_error_that_says_something_else_is_proven(make_repo, was, becomes, call, before, after, asserted):
    result = _checked_js(make_repo, was, becomes)
    assert result.verdict == "proven", report.text(result)
    finding = next(one for one in result.findings if one.call.startswith(call))
    facts = dict(tuple(fact) for fact in finding.facts)
    assert before in facts["before"] and after in facts["now"] and asserted in finding.test_source, (facts, finding.test_source)


@pytest.mark.parametrize("was, becomes", [
    ("'no such item'", "`no item is called ${name}`"),
    ("`none ${Math.random()}`", "'no name'"),
    ("'is negative'", "'must be 0 or more'"),
    ("    this.status = status;\n", "    this.status = status;\n    this.stamp = 1;\n"),
])
def test_a_javascript_error_in_other_words_or_with_more_in_it_is_held(make_repo, was, becomes):
    result = _checked_js(make_repo, was, becomes)
    assert result.verdict == "held" and result.stats.functions, report.text(result)
