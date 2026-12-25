"""What a function tells the objects it is handed is what it does: the mail it sends, the statement it runs, the line it writes.

Found on 24 December 2026: ``mailer.send(user.email, subject="Hello")`` returns nothing, so a function whose whole effect is such a
call did the same in both versions, whatever it told the mailer. Of 15 plain breaks of that kind, llmproof proved one.
"""

from __future__ import annotations

import csv
import io
import json
import sys
from dataclasses import dataclass
from types import SimpleNamespace
from unittest import mock

import pytest

from llmproof import _harness as h
from llmproof import _shapes, engine, render, report, sql, told
from llmproof import outcomes as oc
from llmproof.engine import Options, check

# --------------------------------------------------------- functions that tell other objects things


def notify(user, mailer):
    if user.email and user.active:
        mailer.send(user.email, subject=f"Hello {user.name}")
        return True
    return False


def find(conn, user_id):
    cur = conn.cursor()
    cur.execute("SELECT id, name FROM users WHERE id = %s", (user_id,))
    return cur.fetchone()


def names(conn, city):
    with conn.cursor() as cur:
        cur.execute("SELECT name FROM users WHERE city = %s", (city,))
        return [row[0] for row in cur.fetchall()]


def each_name(cur):
    cur.execute("SELECT name FROM users")
    return [name for (name,) in cur]


def add_user(conn, name):
    with conn:
        conn.execute("INSERT INTO users (name) VALUES (?)", (name,))


async def items(client, url):
    response = await client.get(url, timeout=5)
    return [item["id"] for item in response.json()["items"]]


async def reported(client, order):
    await client.post("/orders", json={"id": order["id"]})
    return order["id"]


async def posted(session, url):
    async with session.post(url) as response:
        response.raise_for_status()
        return await response.json()


def exported(rows, out):
    writer = csv.writer(out, lineterminator="\n")
    for row in rows:
        writer.writerow([row["id"], row["name"]])


def packed(sock, value):
    sock.write(len(value).to_bytes(2, "big") + value.encode())


def loaded(fp):
    return json.load(fp)["name"]


def last(fp, n: int):
    return [line.strip() for line in fp.readlines()][-n:]


def batches(items, sink):
    batch = []
    for item in items:
        batch.append(item)
        if len(batch) == 2:
            sink.send(batch)
            batch.clear()
    sink.send(batch)


def measured(order, metrics):
    metrics.increment("orders")
    return order["total"] * 2


class Config(dict):
    """The ``client`` of ``client.get(url, timeout=5)`` for all its ``get``, before 25 December 2026: every call then raised a TypeError."""


class Chunks:
    def __init__(self, text: str = "") -> None:
        self.text = text

    def read(self, size):
        return self.text[:size].encode()


class Till:
    def __init__(self, open: bool = True) -> None:
        self.open = open

    def ring(self, amount, *, note=""):
        return f"{amount}{note}" if self.open else ""

    @staticmethod
    def rounded(amount):
        return round(amount)


def fetched(client, url):
    return client.get(url, timeout=5).pages


def content(stream):
    return stream.read().decode()


def rung(till, amount):
    return till.ring(till.rounded(amount), note="a")


def wrongly_rung(till, amount):
    return till.ring(amount, 5, note="a")


@pytest.fixture(autouse=True)
def _beside_the_harness(monkeypatch):
    monkeypatch.setitem(sys.modules, "llmproof_shapes", _shapes)
    # the whole suite is one process: the classes of other test files, a pipe that always breaks among them, are no classes of yours
    known = h._your_classes
    monkeypatch.setattr(h, "_your_classes", lambda: (cls for cls in known() if cls.__module__ == __name__ or not cls.__module__.startswith("test_")))


def ran(function, rows: int = 1) -> list:
    """The first inputs llmproof plans for a function, each as its proof writes the call, and what it recorded."""
    target = h.resolve_target(sys.modules[__name__], function.__name__)
    watchdog = SimpleNamespace(ready=lambda timeout: None, deadline=None)
    trees = h.watch_reads(target, watchdog, 5.0, [one for one in function.__code__.co_consts if isinstance(one, str)])
    for p in target.params:
        if p.name in trees:
            p.spec, p.seen = h.refine(p.spec, trees[p.name], h._guess(p)), True
    meta = {"module": __name__, "qualname": function.__name__, "kind": "function",
            "params": [{"name": p.name, "kind": p.kind, "default": p.default} for p in target.params]}
    return [(row, render.call(meta, row, render.Imports())[1], h.call_once(target, row, watchdog, 5.0))
            for row in h.plan(target.params, 200, h.Gen(0, {}))[:rows]]


@pytest.mark.parametrize("function, call", [
    (fetched, "fetched(SimpleNamespace(get=unittest.mock.Mock(return_value=SimpleNamespace(pages='hello'))), 'hello')"),
    (content, "content(BytesIO(initial_bytes=b'data'))"),
    (rung, "rung(Till(open=True), 2.5)"),
    (wrongly_rung, "wrongly_rung(SimpleNamespace(ring=unittest.mock.Mock(return_value='hello')), 2.5)"),
], ids=lambda one: getattr(one, "__name__", ""))
def test_a_class_of_yours_stands_for_an_object_only_if_its_methods_take_the_calls(function, call):
    ((_, text, outcome),) = ran(function)
    assert text == call and outcome["k"] == "ok", (text, outcome)


def told_to(function) -> list:
    """What the objects in the typical call were told, as a finding words it."""
    ((_, _, outcome),) = ran(function)
    return [render.told_as(name.replace(".return_value", "()").replace(".enter_result", ""), call, None)
            for state in outcome["m"].values() for name, calls in told.calls_in(state, "it") for call in calls[1]]


@pytest.mark.parametrize("function, call, calls", [
    (notify, "notify(SimpleNamespace(email='a', active=True, name='b'), SimpleNamespace(send=unittest.mock.Mock(return_value=None)))",
     ["it.send('a', subject='Hello b')"]),
    (find, "find(SimpleNamespace(cursor=unittest.mock.Mock(return_value=SimpleNamespace(execute=unittest.mock.Mock(return_value=None), "
           "fetchone=unittest.mock.Mock(return_value='hello')))), 3)",
     ["it.cursor()", "it.cursor().execute('SELECT id, name FROM users WHERE id = %s', (3,))", "it.cursor().fetchone()"]),
    (names, "names(SimpleNamespace(cursor=unittest.mock.Mock(return_value=nullcontext(enter_result=SimpleNamespace(execute=unittest.mock.Mock("
            "return_value=None), fetchall=unittest.mock.Mock(return_value=[['a'], ['b'], ['c']]))))), 3)",
     ["it.cursor()", "it.cursor().execute('SELECT name FROM users WHERE city = %s', (3,))", "it.cursor().fetchall()"]),
    (each_name, "each_name(unittest.mock.MagicMock(spec=['execute', '__iter__'], execute=unittest.mock.Mock(return_value=None), "
                "**{'__iter__.return_value': [('hello',), ('',), (0,)]}))", ["it.execute('SELECT name FROM users')"]),
    (add_user, "add_user(unittest.mock.MagicMock(spec=['execute', '__enter__', '__exit__'], execute=unittest.mock.Mock(return_value=None), "
               "**{'__enter__.return_value': 'hello'}), 'hello')", ["it.execute('INSERT INTO users (name) VALUES (?)', ('hello',))"]),
    (items, "items(SimpleNamespace(get=unittest.mock.AsyncMock(return_value=SimpleNamespace(json=unittest.mock.Mock(return_value="
            "{'items': [{'id': 'a'}, {'id': 'b'}]})))), 'hello')", ["it.get('hello', timeout=5)", "it.get().json()"]),
], ids=lambda one: getattr(one, "__name__", ""))
def test_the_calls_an_object_gets_are_recorded_with_what_they_were_given(function, call, calls):
    ((_, text, outcome),) = ran(function)
    assert text == call and outcome["k"] == "ok", (text, outcome)
    assert told_to(function) == calls


@pytest.mark.skipif(sys.version_info < (3, 10), reason="contextlib.nullcontext takes no async with before Python 3.10")
def test_what_an_async_with_gives_is_told_things_too():
    assert told_to(posted) == ["it.post('hello')", "it.post().json()", "it.post().raise_for_status()"]


@pytest.mark.parametrize("function, call, held", [
    (exported, "exported([{'id': 'a', 'name': 'b'}, {'id': 'b', 'name': 'c'}], StringIO())", "a,b\nb,c\n"),
    (packed, "packed(BytesIO(), 'hello')", b"\x00\x05hello"),
    (loaded, "loaded(StringIO(initial_value='{\"name\": \"hello\"}'))", '{"name": "hello"}'),
    (last, "last(StringIO(initial_value='a\\nb\\nc\\n'), 3)", "a\nb\nc\n"),
], ids=lambda one: getattr(one, "__name__", ""))
def test_what_is_written_to_and_read_of_is_a_file_in_memory(function, call, held):
    ((_, text, outcome),) = ran(function)
    assert text == call and outcome["k"] == "ok", (text, outcome)
    assert [state["io"][2] for state in outcome["m"].values() if "io" in state] == [h.canon(held)]


def test_most_inputs_get_through():
    for function in (notify, find, names, each_name, add_user, items, exported, packed, loaded, last, batches, measured):
        outcomes = [outcome for _, _, outcome in ran(function, 100)]
        assert sum(outcome["k"] == "ok" for outcome in outcomes) >= len(outcomes) * 0.7, function.__name__


def test_a_list_changed_after_it_was_sent_says_nothing_of_what_was_sent():
    ((_, _, outcome),) = ran(batches)
    ((_, (count, calls)),) = told.calls_in(outcome["m"]["1"], "sink.send")[-1:]
    assert count == 2 and calls == [[{"t": [{"trunc": "changed since"}]}, {"d": []}], [{"t": [{"l": [{"v": "c"}]}]}, {"d": []}]]
    lines = render.assertion("sink", {"k": "ok", "r": outcome["m"]["1"]}, render.Imports())
    assert lines == ["assert sink.send.call_count == 2"], lines  # as [call(ANY), call(['c'])] says it, but for what the mock can't


def test_what_the_code_tells_a_logger_or_its_metrics_is_not_compared():
    ((_, text, outcome),) = ran(measured)
    assert "increment=unittest.mock.Mock(return_value=None)" in text and outcome["r"] == {"f": "5.0"}
    assert not told.holds(outcome["m"]["1"])


# --------------------------------------------------------- what two versions told an object: the same, or not

def call_of(*args, **kwargs) -> list:
    return [h.canon(args), h.canon(kwargs)]


@pytest.mark.parametrize("one, other", [
    (call_of("a", "Hello"), call_of("a", subject="Hello")),
    (call_of("a", subject="Hello"), call_of("a", "Hello")),
    (call_of(to="a", subject="b"), call_of(subject="b", to="a")),
    (call_of("a"), call_of("a", headers=None)),
    (call_of("a", headers=None), call_of("a")),
    (call_of("a"), call_of("a", timeout=10)),
    (call_of(0.1 + 0.2), call_of(0.3)),
    (call_of("SELECT 1"), call_of("select 1")),
], ids=["by name", "by place", "in another order", "a None more", "a None less", "a time limit more", "rounding", "sql"])
def test_one_call_said_two_ways(one, other):
    assert told.same_call(one, other, oc.same_value)


@pytest.mark.parametrize("one, other", [
    (call_of("a", "b"), call_of("b", "a")),
    (call_of("a", subject="Hello"), call_of("a", subjct="Hello")),
    (call_of("a", subject="Hello"), call_of("a")),
    (call_of("a"), call_of("a", bcc="b")),
    (call_of("a", timeout=5), call_of("a", timeout=50)),
    (call_of("a", timeout=5), call_of("a")),
    (call_of("a", name=None), call_of("a", name="b")),
    (call_of(["a"]), call_of(["a", "b"])),
    (call_of("a", "b"), call_of("a", subject="c")),
], ids=["swapped", "misspelt", "one less", "one more", "another time limit", "no time limit", "for None", "a longer list", "by name, another"])
def test_two_calls(one, other):
    assert not told.same_call(one, other, oc.same_value)


def calls_of(*calls, used: bool = False) -> dict:
    return {"calls": [len(calls), list(calls), *([{"used": True}] if used else [])]}


def test_a_question_asked_twice_is_one_question_and_an_order_given_twice_is_two():
    a, b = call_of("a"), call_of("b")
    assert oc.same_value(calls_of(a, used=True), calls_of(a, a, used=True))
    assert oc.same_value(calls_of(a, b, used=True), calls_of(b, a, used=True))
    assert oc.same_value(calls_of(a, b, used=True), calls_of(a, used=True))  # one less shows in what the function does, or it was for nothing
    assert not oc.same_value(calls_of(a, used=True), calls_of(b, used=True))
    assert not oc.same_value(calls_of(a), calls_of(a, a)) and not oc.same_value(calls_of(a, b), calls_of(b, a))
    # what a method gives was told something else, however alike the calls of the method itself
    whole = [{"calls": [1, [call_of()], {"used": True, "gives": {"o": ["types", "SimpleNamespace", {"d": [[{"v": "execute"}, calls_of(one)]]}]}}]}
             for one in (a, b)]
    assert not oc.same_value(*whole) and oc.same_value(whole[0], whole[0])


def returned(value, *calls, used: bool = True) -> dict:
    return {"k": "ok", "r": h.canon(value), "m": {"0": {"o": ["types", "SimpleNamespace", {"d": [[{"v": "fetch"}, calls_of(*calls, used=used)]]}]}}}


def test_a_call_with_nothing_in_it_may_be_left_out():
    # ``if not ids: return []``, where the old code asked db.fetch([]): what that gives, a mock can't say, and a database would say []
    for nothing in ([], (), {}, "", None):
        assert oc.same_outcome(returned([1], call_of(nothing)), returned([])) is None
        assert oc.same_outcome(returned(None, call_of(nothing), used=False), returned(None, used=False)) is None
    assert oc.same_outcome(returned([1], call_of([3])), returned([])) is False
    assert oc.same_outcome(returned([1], call_of([])), returned([2], call_of([]))) is False  # both asked it: the same answer, two results
    assert oc.same_outcome(returned([1], call_of([3])), returned([1])) is True


def test_with_nothing_to_do_what_is_done_with_it_may_be_left_out():
    # ``if not rows: return``, where the old code went through no rows and then called db.commit()
    def added(rows, *commits):
        state = {"o": ["types", "SimpleNamespace", {"d": [[{"v": "execute"}, calls_of()], [{"v": "commit"}, calls_of(*commits)]]}]}
        return {"k": "ok", "r": {"v": 0}, "m": {"0": state, "1": h.canon(rows)}}

    assert oc.same_outcome(added([], call_of()), added([])) is None
    assert oc.same_outcome(added([{"id": 3}], call_of()), added([{"id": 3}])) is False
    assert oc.same_outcome(added([], call_of("all")), added([])) is False


def test_what_only_the_new_version_tells_an_object_is_recorded_and_not_compared():
    before, now = (h.build({"mock": {"ret": {"v": None}, "how": ["new", "awaited"]}}) for _ in range(2))
    now("a").close()
    before, now = h.canon(before), h.canon(now)
    assert now["calls"][:2] == [1, [call_of("a")]] and before["calls"][:2] == [0, []] and oc.same_value(before, now) and oc.same_value(now, before)


def told_things(**methods) -> dict:
    """What a call left that was given one object, whose methods got these calls."""
    return {"k": "ok", "r": {"v": None}, "m": {"0": {"o": ["types", "SimpleNamespace", {"d": [[{"v": name}, calls_of(*calls)] for name, calls in methods.items()]}]}}}


INSERT = "INSERT INTO items VALUES (?, ?)"


@pytest.mark.parametrize("before, now, said", [
    (dict(execute=[call_of(INSERT, ("a", 1)), call_of(INSERT, ("b", 2))], executemany=[]), dict(execute=[], executemany=[call_of(INSERT, [("a", 1), ("b", 2)])]),
     ("0.execute", "0.executemany")),
    (dict(set=[call_of("a", "b")], expire=[call_of("a", 60)]), dict(set=[call_of("a", "b", ex=60)], expire=[]), ("0.expire", "0.set")),
    (dict(send=[call_of("a"), call_of("b")]), dict(send=[call_of(["a", "b"])]), ("0.send", "0.send")),
    (dict(commit=[call_of()], flush=[]), dict(commit=[], flush=[call_of()]), ("0.commit", "0.flush")),
], ids=["all rows at once", "one call for two", "a list of them", "another method"])
def test_what_an_object_is_told_by_another_call_than_before_is_not_compared(before, now, said):
    # Whether db.executemany does for all the rows what db.execute did for each, a mock can't say; the calls hold the same values.
    before, now = told_things(**before), told_things(**now)
    assert oc.same_outcome(before, now) is None and told.elsewhere(before["m"], now["m"], oc.same_value) == said


@pytest.mark.parametrize("before, now", [
    (dict(execute=[call_of(INSERT, ("a", 1)), call_of(INSERT, ("b", 2))], executemany=[]), dict(execute=[], executemany=[call_of(INSERT, [("a", 1)])])),
    (dict(set=[call_of("a", "b")], expire=[call_of("a", 60)]), dict(set=[call_of("a", "b", ex=61)], expire=[])),
    (dict(send=[call_of("a"), call_of("b")]), dict(send=[call_of("a")])),
    (dict(execute=[call_of("DELETE FROM items")], commit=[call_of()]), dict(execute=[call_of("DELETE FROM items")], commit=[])),
    (dict(execute=[call_of("UPDATE t SET a = ?", (1, 2))]), dict(execute=[call_of("UPDATE t SET a = ?", (2, 1))])),
], ids=["a row less", "another value", "one less", "no commit", "swapped"])
def test_what_an_object_is_no_longer_told_is_a_change(before, now):
    before, now = told_things(**before), told_things(**now)
    assert oc.same_outcome(before, now) is False and told.elsewhere(before["m"], now["m"], oc.same_value) is None


def test_another_result_is_a_change_however_the_object_was_told():
    before, now = told_things(commit=[call_of()], flush=[]), told_things(commit=[], flush=[call_of()])
    assert oc.same_outcome(before, dict(now, r={"v": 3})) is False


# --------------------------------------------------------- SQL

def statement(*args, **kwargs):
    return sql.statement([h.canon(one) for one in args], {name: h.canon(one) for name, one in kwargs.items()})


@pytest.mark.parametrize("one, other", [
    (("SELECT * FROM users WHERE name = 'a'",), ("select *\n  from users -- all of them\n where name = ?;", ("a",))),
    (("SELECT * FROM users WHERE id = 3",), ("SELECT * FROM users WHERE id = %s", (3,))),
    (("SELECT * FROM t WHERE id = 3 AND city = 'x y'",), ("SELECT * FROM t WHERE id = %(id)s AND city = %(city)s", {"city": "x y", "id": 3})),
    (("SELECT a FROM t WHERE id = :id", {"id": 3}), ("SELECT a FROM t WHERE id = $1", 3)),
    (("SELECT a FROM t WHERE id = $2 AND x = $1", "a", 3), ("SELECT a FROM t WHERE id = ? AND x = ?", [3, "a"])),
    (("SELECT a::int FROM t",), ("select a :: int from t",)),
    (('SELECT "name" FROM t WHERE x != 3',), ("SELECT name FROM t WHERE x <> 3",)),
    (("INSERT INTO t VALUES (?, ?)", [(1, 2), (3, 4)]), ("insert into t values(?,?)", [(1, 2), (3, 4)])),
    (("SELECT 1 /* one */ + 2",), ("select 1+2",)),
    (("SELECT a FROM t WHERE x LIKE '%%a%%' AND y = %s", ("b",)), ("SELECT a FROM t WHERE x LIKE '%a%' AND y = 'b'",)),
    (("SELECT name FROM t WHERE x = 'O'Brien'",), ("SELECT name FROM t WHERE x = ?", ("O'Brien",))),
    (("SELECT name FROM t WHERE x = '[1, 2.5]'",), ("SELECT name FROM t WHERE x = ?", ([1, 2.5],))),
    (("SELECT name FROM t WHERE x = '{}'",), ("SELECT name FROM t WHERE x = :x", {"x": {}})),
    (("SELECT name FROM t WHERE x = '{'a': 0}'",), ("SELECT name FROM t WHERE x = ?", ({"a": 0},))),
    (("SELECT name FROM t WHERE x = 'a' b 'c' AND y = 'd'",), ("SELECT name FROM t WHERE x = ? AND y = ?", ("a' b 'c", "d"))),
    (("SELECT name FROM t WHERE x = 'a' b 'c'",), ("SELECT name FROM t WHERE x = 'a'' b ''c'",)),
    (("SELECT name FROM t WHERE x = Ada",), ("SELECT name\nFROM t\nWHERE x = %s", ("Ada",))),
    (("SELECT name FROM t WHERE id = -1 AND x = None",), ("SELECT name FROM t WHERE id = ? AND x = ?", (-1, None))),
    (("SELECT name FROM t WHERE price > 2.50 AND n < 3",), ("SELECT name FROM t WHERE price > ? AND n < ?", (2.5, 3.0))),
    (("SELECT name FROM t WHERE x IN ('a',)",), ("SELECT name FROM t WHERE x IN (?)", ("a",))),
    ((f"SELECT name FROM t WHERE x IN {(',',)}",), ("SELECT name FROM t WHERE x IN (?)", (",",))),
    ((f"SELECT name FROM t WHERE x IN {('a', ',)')}",), ("SELECT name FROM t WHERE x IN (?, ?)", ("a", ",)"))),
    (("SELECT name FROM t WHERE x IN ('a' , ) AND y = 'b'",), ("SELECT name FROM t WHERE x IN %s AND y = %s", (("a",), "b"))),
    ((f"SELECT name FROM t WHERE x IN {(chr(10), 'a' + chr(92))}",), ("SELECT name FROM t WHERE x IN (?, ?)", (chr(10), "a" + chr(92)))),
], ids=["values beside it", "a number", "by name", "by name or number", "numbered", "a cast", "a name in quotes", "many rows", "a comment", "percent signs",
        "one that a quote broke", "a list", "a dict", "a dict with a name in it", "a value with two quotes", "one escaped now", "no quotes around it",
        "below zero, and none", "numbers rounded", "a tuple of one", "a tuple of a comma", "a value that ends as a tuple does", "a tuple handed over",
        "a line's end and a backslash as repr writes them"])
def test_one_statement_written_two_ways(one, other):
    assert sql.same(statement(*one), statement(*other)) and sql.same(statement(*other), statement(*one))


@pytest.mark.parametrize("one, other", [
    (("SELECT id FROM users WHERE id = %s AND active", (3,)), ("SELECT id FROM users WHERE id = %s", (3,))),
    (("UPDATE t SET name = ? WHERE id = ?", ("a", 3)), ("UPDATE t SET name = ? WHERE id = ?", (3, "a"))),
    (("SELECT name FROM t",), ("SELECT Name, id FROM t",)),
    (("SELECT x FROM t WHERE x = 'A'",), ("SELECT x FROM t WHERE x = 'a'",)),
    (("INSERT INTO t VALUES (?, ?)", [(1, 2), (3, 4)]), ("insert into t values(?,?)", [(1, 2)])),
    (("SELECT x FROM t WHERE id = %(id)s", {"id": 3}), ("SELECT x FROM t WHERE id = %(id)s", {"id": 4})),
    (("SELECT x FROM t WHERE id = %(id)s", {"id": 3}), ("SELECT x FROM t WHERE id = %(id)s", {"no": 3})),
    (("SELECT x FROM t WHERE id = $1", 3), ("SELECT x FROM t WHERE id = $2", 3)),
    (("SELECT x FROM t WHERE x = name",), ("SELECT x FROM t WHERE x = 'name'",)),
    (("SELECT x FROM t WHERE id = 3 AND active",), ("SELECT x FROM t WHERE id = ?", (3,))),
    (("SELECT x FROM t WHERE id = 3 AND x = 'a'",), ("SELECT x FROM t WHERE id = ? AND x = ?", ("a", 3))),
    (("SELECT x FROM t WHERE version = ?", ("1.10",)), ("SELECT x FROM t WHERE version = ?", ("1.1",))),
    (("SELECT x FROM t WHERE x IN ('a', 'b')",), ("SELECT x FROM t WHERE x IN (?)", ("a",))),
], ids=["a condition less", "values swapped", "a column more", "a value's case", "fewer rows", "another value", "a value by another name", "a number too high",
        "a column and a text", "a condition less and its value beside it", "values beside it in the wrong order", "a text that looks like a number", "a value less"])
def test_two_statements(one, other):
    assert not sql.same(statement(*one), statement(*other))


def test_what_is_no_statement_is_compared_as_any_text():
    assert statement("selected items") is None and statement("Hello", 3) is None and statement(3) is None and statement() is None
    assert statement(sql="SELECT 1").words == statement("select 1").words and statement("select x", None).words == statement("SELECT x").words
    assert not told.same_call(call_of("selected items"), call_of("SELECTED items"), oc.same_value)


# --------------------------------------------------------- the words of a finding, and its proof

def test_a_finding_says_what_was_told_and_its_proof_asserts_what_differs():
    ((row, _, outcome),) = ran(find)
    now = json.loads(json.dumps(outcome).replace(" WHERE id = %s", " WHERE id >= %s"))
    assert oc.same_outcome(outcome, now) is False
    params = [{"name": "conn", "kind": "POSITIONAL_OR_KEYWORD", "default": None}, {"name": "user_id", "kind": "POSITIONAL_OR_KEYWORD", "default": None}]
    before, after = engine._describe_pair(outcome, now, params)
    assert before == "returned 'hello' after calling conn.cursor().execute('SELECT id, name FROM users WHERE id = %s', (3,))"
    assert after == "returned 'hello' after calling conn.cursor().execute('SELECT id, name FROM users WHERE id >= %s', (3,))"
    changes = engine._arg_changes(outcome, now)
    lines, _ = render.body({"module": "shop", "qualname": "find", "kind": "function", "params": params}, row, outcome, render.Imports(), changes)
    assert lines[1:] == ["result = find(conn, 3)", "assert result == 'hello'",
                         "assert conn.cursor.return_value.execute.call_args_list == "
                         "[unittest.mock.call('SELECT id, name FROM users WHERE id = %s', (3,))]"], lines


def test_a_call_no_longer_made_and_one_made_more_often_are_said_so():
    ((_, _, outcome),) = ran(notify)
    silent = json.loads(json.dumps(outcome))
    ((_, calls),) = told.calls_in(silent["m"]["1"], "mailer.send")
    twice = json.loads(json.dumps(outcome))
    ((_, more),) = told.calls_in(twice["m"]["1"], "mailer.send")
    more[:] = [2, more[1] * 2]
    calls[:] = [0, []]
    params = [{"name": "user"}, {"name": "mailer"}]
    assert engine._describe_pair(outcome, silent, params) == ("returned True after calling mailer.send('a', subject='Hello b')",
                                                              "returned True without calling mailer.send")
    assert engine._describe_pair(outcome, twice, params) == ("returned True after calling mailer.send once", "returned True after calling mailer.send twice")
    assert render.assertion("mailer", {"k": "ok", "r": silent["m"]["1"]}, render.Imports()) == ["assert mailer.send.call_count == 0"]


@pytest.mark.filterwarnings("ignore:coroutine")
def test_a_call_no_longer_awaited_does_nothing():
    # ``client.post(...)`` with no await makes a coroutine that nothing runs: the mock counts the call, and no await
    ((row, text, outcome),) = ran(reported)
    target = h.resolve_target(sys.modules[__name__], "reported")

    async def forgets(client, order):
        client.post("/orders", json={"id": order["id"]})
        return order["id"]

    target.call = forgets
    now = h.call_once(target, row, SimpleNamespace(ready=lambda timeout: None, deadline=None), 5.0)
    assert outcome["k"] == now["k"] == "ok" and outcome["r"] == now["r"] and oc.same_outcome(outcome, outcome) is True, (outcome, now)
    assert oc.same_outcome(outcome, now) is False, now
    params = [{"name": "client"}, {"name": "order"}]
    assert engine._describe_pair(outcome, now, params) == (
        "returned 'hello' after awaiting client.post once", "returned 'hello' without awaiting client.post"), text
    lines = render.assertion("client", {"k": "ok", "r": engine._arg_changes(outcome, now)["0"]}, render.Imports())
    assert lines == ["assert client.post.await_count == 1"], lines


def test_an_argument_that_can_not_be_written_is_any():
    given = {"calls": [1, [[{"t": [{"o": ["shop", "User", None]}, {"v": "a"}]}, {"d": [[{"v": "to"}, {"v": "b"}]]}]]]}
    mailer = {"o": ["types", "SimpleNamespace", {"d": [[{"v": "host"}, {"trunc": "same"}], [{"v": "send"}, given]]}]}
    assert render.assertion("mailer", {"k": "ok", "r": mailer}, render.Imports()) == [
        "assert mailer.send.call_args_list == [unittest.mock.call(unittest.mock.ANY, 'a', to='b')]"]


def left(text: str, total: int, open_: bool) -> tuple:
    """A dict and a list of objects, each told something, as a function might leave them."""
    services = {"mail": SimpleNamespace(send=mock.Mock()), "bank": SimpleNamespace(close=mock.Mock(), open=open_)}
    users = [SimpleNamespace(notify=mock.Mock()) for _ in range(2)]
    services["mail"].send("paid", SimpleNamespace(total=total))
    services["bank"].close()
    users[0].notify("hello")
    users[1].notify(text)
    return h.canon(services), h.canon(users)


@pytest.mark.parametrize("now, of_services, of_users", [
    (("paid", 3, True), ["assert services['bank'].open is False"], []),
    (("paid", 4, False), ["assert services['mail'].send.call_args_list == [unittest.mock.call('paid', SimpleNamespace(total=3))]"], []),
    (("open", 3, False), [], ["assert users[1].notify.call_args_list == [unittest.mock.call('paid')]"]),
], ids=["an attribute beside them", "an object it was handed", "one of a list"])
def test_what_objects_in_a_dict_or_a_list_were_told_is_asserted_where_it_differs(now, of_services, of_users):
    for name, before, after, wanted in zip(("services", "users"), left("paid", 3, False), left(*now), (of_services, of_users)):
        assert oc.same_value(before, after) is (not wanted)
        differs = told.differing(before, after, oc.same_value)
        assert (differs == {"trunc": "same"}) if not wanted else render.assertion(name, {"k": "ok", "r": differs}, render.Imports()) == wanted


def test_a_record_that_says_too_little_proves_nothing():
    assert told.same_call([{"trunc": "too many"}, {"d": []}], call_of("a"), oc.same_value)
    with pytest.raises(render.NotRenderable):  # which of its calls differs, isn't known
        render.assertion("mailer", {"k": "ok", "r": {"o": ["types", "SimpleNamespace", {"d": [[{"v": "send"}, {"calls": [1, None]}]]}]}}, render.Imports())
    (_, one), (_, more) = left("paid", 3, False), left("paid", 3, False)
    longer = {"l": more["l"] * 2}
    assert told.differing(one, longer, oc.same_value) == one  # a list of another length: all of it


def test_a_call_too_large_to_record_whole_is_compared_by_what_was_recorded_of_both():
    def sent(place: int, **named) -> list:
        return h._told((place,), named)

    rows = [[n, str(n)] for n in range(300)]
    first = sent(1, rows=rows, subject="Hi")  # of what comes after the rows not even the name is recorded
    assert [key for key, _ in first[1]["d"]] == [{"trunc": "cut"}, {"v": "rows"}]
    for other in (sent(1, rows=rows, subject="Bye"), sent(1, subject="Hi", rows=rows), sent(1, rows=rows)):
        assert told.same_call(first, other, oc.same_value) and told.same_call(other, first, oc.same_value)
    for other in (sent(2, rows=rows, subject="Hi"), sent(1, rows=rows[1:], subject="Hi")):
        assert not told.same_call(first, other, oc.same_value) and not told.same_call(other, first, oc.same_value)


def test_an_object_too_large_to_record_whole_is_taken_apart_by_what_was_recorded_of_it():
    many = {f"n{at}": at for at in range(3000)}

    def after(word: str, **last) -> dict:
        sink = SimpleNamespace(send=mock.Mock(), **many, **last)
        sink.send(word)
        return h.canon(sink)

    one, two = after("a"), after("b", late=mock.Mock())
    assert told.calls_in(one, "sink") == [("sink.send", [1, [call_of("a")]])]
    assert not oc.same_value(one, two)
    lines = render.assertion("sink", {"k": "ok", "r": told.differing(one, two, oc.same_value)}, render.Imports())
    assert lines == ["assert sink.send.call_args_list == [unittest.mock.call('a')]"]
    with pytest.raises(render.NotRenderable):
        render.value(h.canon(SimpleNamespace(**many)), render.Imports())


def test_an_object_made_for_the_code_can_be_built_again_from_its_recipe():
    cursor = h.build({"magic": [{"execute": {"mock": {"ret": {"v": None}}}}, {"__iter__": {"l": [{"t": [{"v": "a"}]}]}, "__enter__": {"v": 1}}]})
    cursor.execute("SELECT 1")
    assert [*cursor] == [*cursor] == [("a",)]
    with cursor as given:
        assert given == 1
    with pytest.raises(AttributeError):
        cursor.fetchall()
    assert told.calls_in(h.canon(cursor), "cursor") == [("cursor.execute", [1, [call_of("SELECT 1")]])]
    failing = h.build({"mock": {"raise": ["builtins", "RuntimeError", "gone"], "how": ["used"]}})
    with pytest.raises(RuntimeError, match="gone"):
        failing("a")
    assert h.canon(failing) == {"calls": [1, [call_of("a")], {"used": True}]}
    assert h.canon(mock.Mock(return_value=3)) == {"calls": [0, []]}  # one your tests made
    assert isinstance(h.build({"new": ["io", "StringIO", {}]}), io.StringIO)


@dataclass
class Tally:
    calls: int


@pytest.mark.parametrize("value, holds", [(mock.Mock(), True), ([SimpleNamespace(send=mock.Mock())], True), (Tally(3), False), ({"calls": [1, []]}, False),
                                          (SimpleNamespace(calls=[1, [], {}]), False)])
def test_something_of_yours_called_calls_is_no_record_of_them(value, holds):
    assert h._holds_calls(h.canon(value)) is told.holds(h.canon(value)) is holds


# --------------------------------------------------------- whole checks

SHOP = '''def welcome(user, mailer):
    if user.email and user.active:
        mailer.send(user.email, subject=f"Welcome, {user.name}")
        return True
    return False


def rename(db, user_id, name):
    db.execute("UPDATE users SET name = ? WHERE id = ?", (name, user_id))
    db.commit()


def names(conn, city):
    with conn.cursor() as cur:
        cur.execute("SELECT name FROM users WHERE city = %s AND active", (city,))
        return [row[0] for row in cur.fetchall()]


def exported(rows, out):
    out.write("id,name\\n")
    for row in rows:
        out.write(f"{row['id']},{row['name']}\\n")


async def reported(client, order):
    await client.post("/orders", json={"id": order["id"], "total": order["total"]})
    return order["id"]
'''


def checked(repo):
    return check(Options(path=str(repo), python=sys.executable, jobs=2, mutants=False))


@pytest.mark.parametrize("was, becomes, said, proof", [
    ("Welcome, {user.name}", "Welcome", "after calling mailer.send('a', subject='Welcome, b')", "assert mailer.send.call_args_list == ["),
    ("    db.commit()\n", "", "after calling db.commit()", "assert db.commit.call_args_list == [unittest.mock.call()]"),
    (" AND active", "", "after calling conn.cursor().execute('SELECT name FROM users WHERE city = %s AND active', (3,))", "execute.call_args_list == ["),
    ("{row['id']},{row['name']}", "{row['name']},{row['id']}", "a,b", "assert out.getvalue() == "),
    ("await client.post", "client.post", "after awaiting client.post once", "assert client.post.await_count == 1"),
], ids=["a mail's subject", "no commit", "a query's condition", "a file's columns", "no await"])
def test_a_break_in_what_a_function_tells_an_object_is_proven(make_repo, was, becomes, said, proof):
    assert SHOP.count(was) == 1, was
    result = checked(make_repo({"shop.py": SHOP}, {"shop.py": SHOP.replace(was, becomes)}))
    (found,) = result.findings
    assert found.kind == "changed" and said in f"{found.expected} {dict(found.facts)}" and proof in found.test_source, report.text(result)


REWRITTEN = SHOP.replace(
    """    if user.email and user.active:
        mailer.send(user.email, subject=f"Welcome, {user.name}")
        return True
    return False
""", """    if not user.email or not user.active:
        return False
    subject = "Welcome, " + user.name
    mailer.send(user.email, subject)
    return True
""").replace('"UPDATE users SET name = ? WHERE id = ?", (name, user_id)', '"update users set name = :name where id = :id", {"id": user_id, "name": name}').replace(
    """        cur.execute("SELECT name FROM users WHERE city = %s AND active", (city,))
        return [row[0] for row in cur.fetchall()]
""", """        cur.execute('''
            SELECT name
            FROM users
            WHERE city = %(city)s AND active
        ''', {"city": city})
        rows = cur.fetchall()
    return [name for name, *_ in rows]
""").replace("""        out.write(f"{row['id']},{row['name']}\\n")
""", """        print(row["id"], row["name"], sep=",", file=out)
""").replace("""    await client.post("/orders", json={"id": order["id"], "total": order["total"]})
""", """    order_id, total = order["id"], order["total"]
    await client.post("/orders", json=dict(total=total, id=order_id), timeout=10)
""")


def test_the_same_told_in_other_words_is_held(make_repo):
    assert all(SHOP.partition(f"def {name}")[2][:200] != REWRITTEN.partition(f"def {name}")[2][:200] for name in ("welcome", "rename", "names", "exported", "reported"))
    result = checked(make_repo({"shop.py": SHOP}, {"shop.py": REWRITTEN}))
    assert not result.findings and result.stats.functions == 5, report.text(result)


def test_a_call_in_place_of_another_is_said_and_not_called_a_break(make_repo):
    old = ("def add_all(db, rows):\n    for row in rows:\n        db.execute(\"INSERT INTO items VALUES (?, ?)\", (row[\"name\"], row[\"price\"]))\n"
           "    db.commit()\n    return len(rows)\n")
    new = ("def add_all(db, rows):\n    db.executemany(\"INSERT INTO items VALUES (?, ?)\", [(row[\"name\"], row[\"price\"]) for row in rows])\n"
           "    db.commit()\n    return len(rows)\n")
    result = checked(make_repo({"shop.py": old}, {"shop.py": new}))
    assert not result.findings, report.text(result)
    assert any("shop.add_all: the change calls `db.executemany` where the old code called `db.execute`, with all that was told" in note
               for note in result.notes), report.text(result)
