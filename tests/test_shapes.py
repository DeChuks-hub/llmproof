"""Inputs for parameters that say little of what they take (no type hint, dict, list, Any): made of what the code reads of them.

Found on 24 December 2026: of 26 plain breaks in such functions, llmproof proved 1. ``total({'a': 1})`` ended in ``KeyError: 'lines'``
in both versions, and so did every other input, so nothing was compared and the change was held.
"""

from __future__ import annotations

import ast
import builtins
import collections
import copy
import datetime
import enum
import inspect
import itertools
import json
import math
import re
import sys
import time
from decimal import Decimal
from operator import itemgetter
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from llmproof import _harness as h
from llmproof import _shapes, engine, report, targets
from llmproof.engine import Options, check

# --------------------------------------------------------- functions that say nothing, or little, of what they take

RATES = {"EUR": 1.0, "USD": 1.1}


def total(order):
    return sum(line["price"] * line["qty"] for line in order["lines"])


def full_name(user):
    return f"{user['first']} {user['last']}".strip()


def by_city(rows: List[dict]):
    out: dict = {}
    for row in rows:
        out[row["city"]] = out.get(row["city"], 0) + row["amount"]
    return out


def due(cart: dict, code: str):
    return cart["total"] * 0.9 if code == "SAVE10" and cart["total"] >= 50 else cart["total"]


def city(user):
    return user["address"]["city"].title()


def latest(events):
    return max(events, key=lambda e: e["at"])["name"]


def active(data: Any):
    return [d["id"] for d in data if d.get("active")]


def address(config: Dict[str, Any]):
    host, port = config["host"], config["port"]
    return host if port in (80, 443) else f"{host}:{port}"


def handle(event):
    body = json.loads(event["body"])
    return {"status": 200, "next": body["n"] + 1}


def paid(invoice):
    done = dict(invoice)
    done["paid"] = done["amount"] - done.get("refund", 0)
    return done


def on_shelf(item):
    return item.name.upper() if item.stock > 0 else "sold out"


def average(samples):
    return sum(s.value for s in samples) / len(samples) if samples else 0


def receipt(order):
    return f"{order.customer.name}: {order.total():.2f}"


def distance(a, b):
    (x1, y1), (x2, y2) = a, b
    return abs(x1 - x2) + abs(y1 - y2)


def keep(values, wanted):
    return [v for v in values if wanted(v)]


def age(born, today):
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def flip(grid):
    return [[row[i] for row in grid] for i in range(len(grid[0]))]


def add_to(cart, item):
    if item["id"] in cart:
        cart[item["id"]]["qty"] += item["qty"]
    else:
        cart[item["id"]] = dict(item)
    return cart


def flatten(data):
    out = []
    for one in data:
        out += flatten(one) if isinstance(one, (list, tuple)) else [one]
    return out


def price_of(prices, name):
    return prices[name] * 2


def summary(sales):
    return "\n".join(f"{region}: {sum(amounts):.2f}" for region, amounts in sales.items())


def convert(amount, currency):
    return amount * RATES[currency]


class User:
    def __init__(self, id, name, email=None):
        self.id, self.name, self.email = id, name, email


def user_from(row):
    return User(**row)


def born_in(row):
    return datetime.datetime.strptime(row["born"], "%d/%m/%Y").year


def ends(row):
    return datetime.date.fromisoformat(row["start"]) + datetime.timedelta(days=row["days"])


def owed(lines: list):
    return sum(Decimal(line["amount"]) for line in lines)


def size(node):
    return 1 + sum(size(child) for child in node.children)


def depth(tree):
    return 0 if tree is None else 1 + max(depth(tree.left), depth(tree.right))


def cheapest(products):
    return sorted(products, key=itemgetter("price"))[0]["name"]


def length(point):
    x, y = point
    return math.sqrt(x ** 2 + y ** 2)


def setting(line):
    key, value = line.split("=")
    return key.strip(), int(value)


def teams(rows):
    out = collections.defaultdict(list)
    for row in rows:
        out[row["team"]].append(row["name"])
    return dict(out)


def updated(user, changes):
    for key, value in changes.items():
        setattr(user, key, value)
    return user


def chunk(items, size):
    return [items[i:i + size] for i in range(0, len(items), size)]


def notify(user, mailer):
    if user.email and user.active:
        mailer.send(user.email, subject=f"Hello {user.name}")
        return True
    return False


def export(order):
    if order["status"] not in ("open", "paid"):
        raise ValueError("bad status")
    return json.dumps({"id": order["id"], "due": order["qty"] * order["price"]})


def area(shape):
    if shape["type"] == "circle":
        return 3.14 * shape["r"] ** 2
    if shape["type"] == "box":
        return shape["w"] * shape["h"]
    raise ValueError(shape["type"])


def debug(settings: Optional[dict] = None):
    return bool(settings and settings.get("debug", False))


def evens(numbers):
    for number in numbers:
        if number % 2 == 0:
            yield number


def volume(boxes):  # up to Python 3.10, on Windows, a loop goes on to the unpacking without a note of where it is
    total = 0
    for width, height, depth in boxes:
        total += width * height * depth
    return total


def all_names(rows):
    return [name for (name,) in rows]


class Size(enum.Enum):
    S = 1
    M = 2
    L = 3


def shipped(order: dict, kind: str, vip: bool, size: Size, note=None):  # each way behind a parameter that has a hint, or a default
    if kind == "slow":
        return order["days"]
    if vip:
        return order["points"] * 2
    if size is Size.L:
        return order["weight"]
    return order["total"] if note is not None else order["note"]


# {} a dict with these keys ("?": the code can do without it), <> an object with these attributes, [] a list, () a tuple, a -> b a
# table; a value is number (int or float), text (str or bytes), sized (it has a length), ordered (it is less than another), or ? if
# nothing is known of it; ~ what the code compares it to.
LEARNT = {
    total: "order: {lines: [{price: number, qty: number}]}",
    full_name: "user: {first: ?, last: ?}",
    by_city: "rows: [{city: ?, amount: number}]",
    due: "cart: {total: number~50}",
    city: "user: {address: {city: text}}",
    latest: "events: [{at: ordered, name: ?}]",
    active: "data: [{active?: ?, id: ?}]",
    address: "config: {host: ?, port: number~80,443}",
    handle: "event: {body: json {n: number}}",
    paid: "invoice: {amount: number, refund?: number, paid?: ?}",
    on_shelf: "item: <stock: number~0, name: text>",
    average: "samples: [<value: number>]",
    receipt: "order: <customer: <name: ?>, total(): number>",
    distance: "a: (number, number); b: (number, number)",
    keep: "values: [?]; wanted: call",
    age: "born: date/datetime; today: date/datetime",
    flip: "grid: [[?]]",
    add_to: "cart: ? -> {qty: number}; item: {id: ?, qty: number}",
    flatten: "data: [[?] or any]",
    price_of: "prices: ? -> number; name: ?",
    summary: "sales: ? -> [number]",
    convert: "amount: number; currency: str~EUR,USD",
    user_from: "row: {id: ?, name: ?}",
    born_in: "row: {born: str like %d/%m/%Y}",
    ends: "row: {start: str like date, days: number}",
    owed: "lines: [{amount: number}]",
    size: "node: <children: [<children: [<children: sized>]>]>",
    depth: "tree: <left: <left: none, right: none> or none, right: <left: none, right: none> or none>",
    cheapest: "products: [{price: ordered, name: ?}]",
    length: "point: (number, number)",
    setting: "line: text in 2 at =",
    teams: "rows: [{team: ?, name: ?}]",
    updated: "user: <key?: ?>; changes: str -> ?",
    chunk: "items: list/str; size: int",
    notify: "user: <email: ?, active: ?, name: ?>; mailer: <send(): call>",
    export: "order: {status: str~open,paid, id: ? or any, qty: number, price: number}",
    area: "shape: {type: str~circle,box, r: number, w: number, h: number}",
    debug: "settings: {debug?: bool}",
    evens: "numbers: [number]",
    volume: "boxes: [(number, number, number)]",
    all_names: "rows: [(?)]",
    shipped: "order: {days: ?, points: number, total: ?, weight: ?, note: ?}; note: ?",
}
WORDS = {("int", "float"): "number", ("str", "bytes"): "text", ("list", "str", "dict", "set"): "sized", _shapes._ORDERED: "ordered", (): "?"}


def said(tree: dict) -> str:
    """What was seen of a value, in short."""
    shape, more = tree["is"], "".join(f" or {kind}" for kind in tree["or"])
    if shape in ("record", "object"):
        called, maybe = tree.get("methods", ()), tree["maybe"]
        held = ", ".join(f"{name}{'?' * (name in maybe)}{'()' * (name in called)}: {said(one)}" for name, one in tree["of"].items())
        return ("{%s}" if shape == "record" else "<%s>") % held + more
    if shape == "table":
        return f"{said(tree['key'])} -> {said(tree['value'])}" + more
    if shape in ("tuple", "list"):
        return ("(%s)" if shape == "tuple" else "[%s]") % ", ".join(map(said, tree["of"] if shape == "tuple" else [tree["item"]])) + more
    if shape in ("json", "call"):
        return ("json " if shape == "json" else "" if tree["of"]["is"] != "plain" or tree["of"]["kinds"] else "call") + \
            (said(tree["of"]) if shape == "json" or tree["of"]["is"] != "plain" or tree["of"]["kinds"] else "") + more
    near = "~" + ",".join(map(str, tree["near"])) if tree["near"] else ""
    apart = f" in {tree['apart'][1]} at {tree['apart'][0]}" if tree["apart"] else ""
    return WORDS.get(tuple(tree["kinds"]), "/".join(tree["kinds"])) + near + (f" like {tree['form']}" if tree["form"] and not apart else "") + apart + more


@pytest.fixture(autouse=True)
def _beside_the_harness(monkeypatch):
    """The harness finds _shapes.py beside it as llmproof_shapes, where a check runs it."""
    monkeypatch.setitem(sys.modules, "llmproof_shapes", _shapes)
    # the whole suite is one process: the classes of other test files, a pipe that always breaks among them, are no classes of yours
    known = h._your_classes
    monkeypatch.setattr(h, "_your_classes", lambda: (cls for cls in known() if cls.__module__ == __name__ or not cls.__module__.startswith("test_")))


def texts(function) -> list:
    """The texts in a function's code, the keys it reads among them."""
    found, codes = [], [function.__code__]
    for code in codes:
        codes += [one for one in code.co_consts if hasattr(one, "co_consts")]
        found += [one for one in code.co_consts if type(one) is str]
    return found


def read(qualname: str, module=None) -> dict:
    target = h.resolve_target(module or sys.modules[__name__], qualname)
    watchdog = SimpleNamespace(ready=lambda timeout: None, deadline=None)
    return h.watch_reads(target, watchdog, 5.0, texts(target.call) if target.kind == "function" else [])


def returned(function, trees: dict) -> tuple:
    """On how many of the inputs planned for it a function returns, given what is known of its parameters, and how many those are."""
    params, _ = h._params_of(function, skip_first=False)
    for p in params:
        if p.name in trees:
            p.spec, p.seen = h.refine(p.spec, trees[p.name], h._guess(p)), True
    count, rows = 0, h.plan(params, 200, h.Gen(0, {}))
    for row in rows:
        try:
            result = function(*map(h.build, copy.deepcopy(row)))
            count += len([*result] if inspect.isgenerator(result) else [0]) >= 0
        except Exception:
            pass
    return count, len(rows)


@pytest.mark.parametrize("function", LEARNT, ids=lambda one: one.__name__)
def test_what_the_code_reads_of_an_argument_is_learnt(function):
    trees = json.loads(json.dumps(read(function.__name__)))  # as plain JSON: it goes from one process to another
    assert "; ".join(f"{name}: {said(tree)}" for name, tree in trees.items()) == LEARNT[function]


# Of 100 inputs made for a function, on how many it returns: nearly all, but for these, where the values must fit one another too
FEWER = {price_of: 15, flip: 40, convert: 40, setting: 50, area: 50, export: 50}


@pytest.mark.parametrize("function", LEARNT, ids=lambda one: one.__name__)
def test_a_function_returns_on_the_inputs_made_of_what_it_reads(function):
    (before, _), (now, planned) = returned(function, {}), returned(function, read(function.__name__))
    assert now >= planned * FEWER.get(function, 85) / 100
    assert before < 30 or function in (evens, flatten, chunk, debug)  # these took what a parameter's name suggests all along


def truthy(lst):
    return "-".join(str(x) for x in lst if x)


def shouted(data):
    return [str(one) + "!" for one in data if one]


def reached(users):
    return [user["email"] for user in users if user["email"]]


@pytest.mark.parametrize("function, typical", [
    (truthy, ["a", "", "b"]),  # its name has no word for one of them, and says of the list alone that it is one
    (shouted, ["a", "", "b"]),
    (reached, [{"email": "a"}, {"email": None}]),
])
def test_a_typical_list_holds_plain_things_and_one_that_counts_as_nothing(function, typical):
    (tree,) = read(function.__name__).values()
    for spec in (h.refine(("any",), tree, True), h.refine(("list", ("any",)), tree)):  # with no hint, and with ``list``
        assert h.build(h.Gen(0, {}).typical(spec)) == typical


@pytest.mark.parametrize("hint, typical", [(List[Optional[int]], [1, None, 2]), (List[Optional[str]], ["a", None, "b"]), (List[Optional[bool]], [False, None, True])])
def test_a_typical_list_of_what_may_be_missing_starts_with_one_that_isnt(hint, typical):
    assert h.build(h.Gen(0, {}).typical(h.describe(hint)[0])) == typical


def test_what_a_method_reads_of_its_object_and_of_what_that_holds_is_learnt():
    trees = read("Cart.total")
    assert {name: said(tree) for name, tree in trees.items()} == {"self": "<items: [{price: number, qty: number}]>", "off": "number"}


class Cart:
    def __init__(self, items, owner: str = "ada"):
        self.items, self.owner = items, owner

    def total(self, off=None):
        return sum(item["price"] * item["qty"] for item in self.items) - (off or 0)


class Account:
    def __init__(self, balance, limit):
        self.balance, self.limit = balance, limit


class Statement:
    def __init__(self, lines: list):
        self.balance, self.limit, self.lines = 0, 0, lines


def owing(account):
    return max(account.balance - account.limit, 0)


def test_an_object_is_of_your_class_that_has_what_the_code_reads():
    tree = read("owing")["account"]
    assert tree["class"] == [__name__, "Account"]
    spec = h.refine(("any",), tree)
    assert spec[0] == "class" and spec[1] is Account
    # one whose constructor doesn't say what gives it that would only be a guess: any object with these two stands for it
    assert h.refine(("any",), dict(tree, **{"class": [__name__, "Statement"]}))[0] == "object"
    assert h.refine(("any",), dict(tree, **{"class": [__name__, "Gone"]}))[0] == "object"  # the change took it away


def test_no_class_of_python_or_of_llmproofs_own_is_yours():
    import _hashlib  # noqa: F401  # a module in C beside Python's library on Windows, whose HASH has a digest_size

    assert h._own_module(__name__) and not h._own_module("_hashlib") and not h._own_module("json") and not h._own_module(h.__name__)
    seen = _shapes.Seen("x")
    seen.held("attrs", "digest_size")
    assert h._class_with(seen.tree()) is None


# --------------------------------------------------------- the calls with stand-ins

def spins(queue):
    while True:
        queue.poll()


def climbs(node):
    return climbs(node.parent)


def shouts(name):
    raise RuntimeError(name["first"])


@pytest.mark.parametrize("function, learnt", [(spins, "<poll(): call>"), (climbs, None), (shouts, "{first: ?}")], ids=lambda one: getattr(one, "__name__", ""))
def test_a_function_that_never_ends_or_always_fails_is_let_go_and_all_is_as_it_was(function, learnt):
    names = ("isinstance", "hasattr", "getattr", "setattr", "callable")
    was, began = [getattr(builtins, name) for name in names] + [json.loads, json.JSONEncoder.default], time.monotonic()
    (tree,) = read(function.__name__).values()
    assert learnt is None or said(tree) == learnt
    assert time.monotonic() - began < _shapes.SECONDS * _shapes.SLOWER + 3  # so much where other work has the processor
    assert [getattr(builtins, name) for name in names] + [json.loads, json.JSONEncoder.default] == was


def joined(row):
    return "-".join([row["a"]]) + "-".join([row["b"]]) + "-".join([row["c"]]) + "-".join([row["d"]]) + "-".join([row["e"]]) + "-".join([row["f"]])


def tidied(row):
    return {key: re.sub(r"\\s+", " ", row[key]) for key in ("a", "b", "c", "d", "e", "f")}


def nights(row):
    first, last = datetime.datetime.strptime(row["a"], "%Y-%m-%d"), datetime.datetime.strptime(row["b"], "%Y-%m-%d")
    return (last - first).days * row["c"], ",".join([row["d"], row["e"]]), row["f"]


def parted(row):
    return [*map(re.compile(" +").split, (row["a"], row["b"]))], [*map(re.compile(",").split, (row["c"], row["d"], row["e"]))], row["f"]


@pytest.mark.parametrize("function", [joined, tidied, nights, parted], ids=lambda one: one.__name__)
def test_each_value_that_is_refused_in_the_same_words_is_learnt(function):
    # A function written in C says the same of each value it doesn't take. The second one was taken for a sign that the first
    # guess was wrong, so no input ever got past the second date of a stay, and nothing of the function was checked.
    seen = _shapes.Seen("row")
    assert _shapes.look([seen], lambda: function(_shapes.given(seen))) == ""
    assert sorted(seen.keys) == [*"abcdef"]


def listed(row):
    return ", ".join([row["name"], row["city"], str(row["count"]), f"{row['price']:.2f}", "%d" % int(row["year"])])


def test_what_is_refused_is_told_from_what_was_made_a_text_on_the_line():
    # The price was the last value the code took before join refused the name, and was said to be a text for it.
    seen = _shapes.Seen("row")
    assert _shapes.look([seen], lambda: listed(_shapes.given(seen))) == ""
    assert {name: one.real for name, one in seen.keys.items()} == {"name": True, "city": True, "count": False, "price": False, "year": False}
    assert seen.keys["name"].kinds() == seen.keys["city"].kinds() == ["str"] and "str" not in seen.keys["price"].kinds()


def test_a_busy_machine_learns_as_much_as_an_idle_one(monkeypatch):
    # On 25 December 2026 a correct change was "proven" to break: db.executemany(...) in place of db.execute(...). While other work had the
    # processor, the two seconds that llmproof watches for were over before it saw the call, so the db it made had no executemany.
    clock = itertools.count(step=0.5)  # each look at it is half a second later
    monkeypatch.setattr(_shapes, "time", SimpleNamespace(monotonic=lambda: float(next(clock)), process_time=time.process_time))
    seen = _shapes.Seen("row")
    _shapes.look([seen], lambda: joined(_shapes.given(seen)))
    assert set("abcdef") <= set(seen.tree()["of"])


def test_calls_that_wait_are_let_go_too(monkeypatch):
    clock = itertools.count(step=10.0)
    monkeypatch.setattr(_shapes, "time", SimpleNamespace(monotonic=lambda: float(next(clock)), process_time=lambda: 0.0))
    calls = []
    _shapes.look([_shapes.Seen("row")], lambda: calls.append(1))
    assert len(calls) == 1


def test_few_calls_are_enough():  # price * qty is new each time: that alone is no news
    calls = [0]
    seen = _shapes.Seen("order")

    def call():
        calls[0] += 1
        return total(_shapes.given(seen))

    assert _shapes.look([seen], call) == "" and calls[0] <= 4


# --------------------------------------------------------- what the inputs for two versions are made of

def tree_of(function) -> dict:
    (tree,) = read(function.__name__).values()
    return tree


def before(line):
    return line["price"] * line["qty"]


def with_off(line):
    return line["price"] * line["qty"] - line["off"]


def maybe_off(line):
    return line["price"] * line["qty"] - line.get("off", 0)


def other_name(line):
    return line["price"] * line["quantity"]


def passed_on(line):
    return line


def test_inputs_hold_what_the_old_code_reads_and_the_rest_is_named():
    def fresh_of(old, new):
        fresh: list = []
        return said(_shapes.agreed(tree_of(old), tree_of(new), fresh)), [(one["name"], one["needed"], one["gone"]) for one in fresh]

    both = "{price: number, qty: number}"
    assert fresh_of(before, before) == (both, [])
    assert fresh_of(before, with_off) == (both, [("off", True, [])])
    assert fresh_of(before, maybe_off) == (both, [("off", False, [])])
    assert fresh_of(before, other_name) == (both, [("quantity", True, ["qty"])])
    assert fresh_of(with_off, before) == ("{price: number, qty: number, off: number}", [])
    assert fresh_of(passed_on, before) == (both, [])  # the old one says nothing of it: then as the new one has it
    assert fresh_of(before, passed_on) == (both, [])


def before_as_object(line):
    return line.price * line.qty


def test_a_dict_that_became_an_object_is_no_name_made_up():
    for old, new, shape in ((before, before_as_object, "object"), (before_as_object, before, "record")):
        fresh: list = []
        assert _shapes.agreed(tree_of(old), tree_of(new), fresh) == tree_of(old)
        assert [(one["name"], one["is"], one["gone"], one["class"]) for one in fresh] == [("price", shape, [], None), ("qty", shape, [], None)]


def label(row):
    return f"{row[0]}: {row[1]}"


def label_and_more(row):
    return f"{row[0]}: {row[1]} ({row[2]})"


def is_open(order):
    return order["status"] == "paid"


def is_open_now(order):
    return order["status"] == "open"


def test_a_place_only_the_new_code_reads_is_named_and_what_both_compare_with_is_kept():
    fresh: list = []
    assert said(_shapes.agreed(tree_of(label), tree_of(label_and_more), fresh)) == "(?, ?)" and [one["name"] for one in fresh] == [2]
    assert said(_shapes.agreed(tree_of(is_open), tree_of(is_open_now), [])) == "{status: str~paid,open}"


# --------------------------------------------------------- which functions are watched

HELD = '''from typing import Any, Dict, List, Optional


class Cart:
    def __init__(self, items, owner="ada"):
        self.items = items

    def total(self) -> int: ...

    @staticmethod
    def rounded(price: float) -> float: ...


class Point:
    def __init__(self, x: int, y: int):
        self.x = x

    def length(self) -> float: ...

    def moved(self, by) -> "Point": ...


'''


@pytest.mark.parametrize("function, open_ended", [
    ("def f(x): ...", True), ("def f(x: int): ...", False), ("def f(x: dict): ...", True), ("def f(x: Dict[str, Any]): ...", True),
    ("def f(x: Dict[str, int]): ...", False), ("def f(x: List[dict]): ...", True), ("def f(x: List[str]): ...", False),
    ("def f(x: Optional[dict] = None): ...", True), ("def f(x: 'dict | None' = None): ...", True), ("def f(x: object): ...", True),
    ("def f(x=None): ...", True), ("def f(x=3): ...", False), ("def f(x: int = None): ...", False), ("def f(): ...", False),
    ("def f(*names, **options): ...", False), ("def f(n: int, *, x): ...", True), ("async def f(x): ...", True),
    ("def f(cart: Cart): ...", True), ("def f(point: Point): ...", False), ("def f(points: List[Point]): ...", False),
    ("Cart.total", True), ("Cart.rounded", False), ("Point.length", False), ("Point.moved", True)])
def test_a_function_is_watched_where_a_parameter_of_its_own_or_of_its_object_says_little(function, open_ended):
    name = function if " " not in function else "f"
    tree = ast.parse(HELD + (function if " " in function else ""))
    node = next(one for held in ast.walk(tree) if isinstance(held, (ast.Module, ast.ClassDef)) for one in held.body
                if isinstance(one, (ast.FunctionDef, ast.AsyncFunctionDef)) and one.name == name.rpartition(".")[2])
    assert targets._leaves_open(name, node, tree) is open_ended


# --------------------------------------------------------- whole checks

SHOP = '''import json
from datetime import datetime


class Account:
    def __init__(self, balance, limit):
        self.balance = balance
        self.limit = limit


def total(order):
    return sum(line["price"] * line["qty"] for line in order["lines"])


def by_city(rows: list) -> dict:
    out = {}
    for row in rows:
        out[row["city"]] = out.get(row["city"], 0) + row["amount"]
    return out


def owing(account):
    over = account.balance - account.limit
    return over if over > 0 else 0


def receipt(order):
    return f"{order.customer.name}: {order.total():.2f}"


def handle(event: dict) -> dict:
    body = json.loads(event["body"])
    return {"status": 200, "next": body["n"] + 1}


def tidy(user):
    return user["name"].strip()


def nights(stay):
    first = datetime.strptime(stay["from"], "%Y-%m-%d")
    last = datetime.strptime(stay["to"], "%Y-%m-%d")
    return (last - first).days
'''
BREAKS = {'line["price"] * line["qty"]': 'line["price"]', 'out.get(row["city"], 0) + row["amount"]': 'row["amount"]', "if over > 0": "if over > 1",
          ":.2f": ":.1f", 'body["n"] + 1': 'body["n"]', 'user["name"].strip()': 'str(user["name"]).strip()', "(last - first).days": "(last - first).days + 1"}


def changed(code: str, swaps: dict) -> str:
    for old, new in swaps.items():
        assert code.count(old) == 1, old
        code = code.replace(old, new)
    return code


def checked(repo):
    return check(Options(path=str(repo), python=sys.executable, mutants=False, jobs=2))


def test_a_break_in_a_function_that_says_nothing_of_what_it_takes_is_proven(make_repo):
    result = checked(make_repo({"shop.py": SHOP}, {"shop.py": changed(SHOP, BREAKS)}))
    text = report.text(result)
    shown = {f.function.partition(".")[2]: f.call for f in result.findings if f.kind == "changed"}
    assert sorted(shown) == ["by_city", "handle", "nights", "owing", "receipt", "total"], text  # each with a test that passes on the old code
    assert shown["owing"].startswith("owing(Account(balance=") and shown["receipt"].startswith("receipt(SimpleNamespace(customer=SimpleNamespace(name="), text
    assert shown["total"] == "total({'lines': [{'price': 1.5, 'qty': 1}, {'price': 2.5, 'qty': 2}]})" and result.stats.functions == 7, text


STORE = '''class Account:
    def __init__(self, balance, limit):
        self.balance = balance
        self.limit = limit


def line(price, qty):
    return {"price": price, "qty": qty}


def due(line):
    return line["price"] * line["qty"]


def total(order):
    return sum(row["price"] * row["qty"] for row in order["rows"])


def target(request):
    return request.path.rstrip("/")


def owing(account):
    return max(account.balance - account.limit, 0)


def label(row):
    return f"{row[0]}: {row[1]}"
'''


def test_a_name_only_the_new_code_reads_is_a_break_only_where_the_change_made_it_up(make_repo):
    new = changed(STORE, {'"qty": qty}': '"qty": qty, "off": 0}', 'line["qty"]\n': 'line["qty"] - line["off"]\n', 'row["qty"] for': 'row["quantity"] for',
                          'request.path.rstrip("/")': 'request.path.rstrip("/") + "?" + request.query', "account.limit, 0": "account.credit_limit, 0",
                          "{row[1]}": "{row[1]} {row[2]}"})
    result = checked(make_repo({"store.py": STORE}, {"store.py": new}))
    text = report.text(result)
    shown = {f.function.partition(".")[2]: f.actual for f in result.findings if f.function not in ("store.line",)}
    assert sorted(shown) == ["owing", "total"], text
    assert "KeyError" in shown["total"] and "credit_limit" in shown["owing"], text
    notes = " ".join(result.notes)
    assert all(said in notes for said in ("due: the change reads `line['off']`, which the old code did not", "target: the change reads `request.query`",
                                          "label: the change reads `row[2]`")), text
    assert "check that each caller gives it" in notes and "quantity" not in notes and "credit_limit" not in notes, text


BY_KEY = '''def due(line):
    return line["price"] * line["qty"]


def vat(line):
    return line.get("price", 0) * 0.2
'''
BY_NAME = '''def due(line):
    return line.price * line.qty


def vat(line):
    return line.price * 0.2
'''


@pytest.mark.parametrize("old, new", [(BY_KEY, BY_NAME), (BY_NAME, BY_KEY)], ids=["to objects", "to dicts"])
def test_a_move_from_dicts_to_objects_or_back_is_no_break(make_repo, old, new):
    result = checked(make_repo({"order.py": old}, {"order.py": new}))
    assert not result.findings, report.text(result)
    notes = " ".join(result.notes)
    assert all(f"order.{name}: the change reads `line" in notes for name in ("due", "vat")), report.text(result)


SEALED = '''import zlib


def opened(packet):
    if zlib.crc32(packet["data"].encode()) + 7 != packet["sum"]:
        raise ValueError("damaged")
    return packet["data"]


def settled(day):
    if not day["start"] == day["end"] == day["last"]:
        raise ValueError("still open")
    return day["start"]
'''


def test_a_function_no_input_got_through_is_named_and_not_counted_and_one_that_let_few_in_says_how_few(make_repo):
    new = changed(SEALED, {'return packet["data"]': 'return packet["data"][1:]', 'return day["start"]': 'return day["end"]'})
    result = checked(make_repo({"seal.py": SEALED}, {"seal.py": new}))
    assert not result.findings and result.stats.functions == 1, report.text(result)
    notes = " ".join(result.notes)
    assert "skipped seal.opened: in the old version too, each input llmproof made ended in an error (ValueError: damaged)" in notes, report.text(result)
    few = re.search(r"seal\.settled: in the old version too, (\d+) of the (\d+) inputs .+ were compared on (\d) only", notes)
    assert few and int(few[1]) + int(few[3]) == int(few[2]) >= 200, report.text(result)


# --------------------------------------------------------- what llmproof had not seen

def raised(name: str, said: str) -> dict:
    return {"k": "raise", "x": ["builtins", name], "msg": said}


PLAIN = {"is": "plain", "name": "x", "kinds": [], "near": [], "form": "", "apart": None, "hashed": False, "tested": False, "or": []}
TOLD_OF = {"db": {"is": "object", "name": "db", "of": {"execute": PLAIN, "commit": PLAIN}, "maybe": [], "methods": [], "class": None, "or": []},
           "rows": {"is": "list", "name": "rows", "least": 0, "or": [], "item":
                    {"is": "record", "name": "row", "of": {"name": PLAIN, "price": PLAIN}, "maybe": [], "or": []}}}
ROWS = [{"ns": {}}, {"l": [{"d": [[{"v": "name"}, {"v": "a"}], [{"v": "price"}, {"v": 3}]]}]}]


@pytest.mark.parametrize("now, code, found", [
    (raised("AttributeError", "'types.SimpleNamespace' object has no attribute 'executemany'"), "", ("executemany", "db", "object")),
    (raised("KeyError", "'discount'"), "row['discount']", ("discount", "row", "record")),
    (raised("KeyError", "'discount'"), 'row["discount"]', ("discount", "row", "record")),
    (raised("KeyError", "'a'"), "PRICES[row['name']]", None),
    (raised("KeyError", "'price'"), "row.pop('price'); row['price']", None),
    (raised("AttributeError", "'dict' object has no attribute 'total'"), "row.total", None),
    (raised("AttributeError", "'types.SimpleNamespace' object has no attribute 'commit'"), "", None),
    (raised("TypeError", "unsupported operand type(s)"), "", None),
], ids=["an attribute", "a key", "a key in other quotes", "a key of a table of yours", "a key the old code reads too", "of another kind", "one the old code reads",
        "another error"])
def test_a_name_that_llmproof_had_not_seen_the_change_read_is_known_by_the_error(now, code, found):
    name = engine._unlearnt(TOLD_OF, now, ROWS, code)
    assert (name and (name["name"], name["of"], name["is"])) == found


def test_an_input_that_ends_for_want_of_such_a_name_is_not_compared(tmp_path):
    (tmp_path / "shop.py").write_text("def add_all(db, rows):\n    db.executemany(rows)\n", encoding="utf-8")
    t = targets.Target("shop.py", "shop", ".", "add_all", 1, 2, {2}, {})
    t.shapes = TOLD_OF
    run = engine._Run.__new__(engine._Run)
    run.root, run.given = tmp_path, {}
    ok, ended = {"k": "ok", "r": {"v": None}}, raised("AttributeError", "'types.SimpleNamespace' object has no attribute 'executemany'")
    pairs = [(ok, ended), (ok, raised("TypeError", "no")), (ok, dict(raised("ValueError", "no rows"), deliberate=True))]
    assert run._ended_short(t, {"inputs": [ROWS] * 3}, pairs, [0, 1, 2]) == ({0}, [])
    assert [one["name"] for one in t.fresh] == ["executemany"]  # which a note names
