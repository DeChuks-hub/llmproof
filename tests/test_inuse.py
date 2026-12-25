"""A class in use (inuse.py): which calls are made in turn on one object, whether they show a change that no single call shows, and what
llmproof makes of it: the finding, the method it names, and the test."""

from __future__ import annotations

import random
import sys
from types import SimpleNamespace

import pytest

from llmproof import _harness as h
from llmproof import engine, inuse
from llmproof import outcomes as oc
from llmproof.engine import Options, check

# ------------------------------------------------ which runs show a change: classes before and after it, no harness


class Stack:
    def __init__(self):
        self.held = []

    def push(self, item: int):
        self.held.append(item)

    def pop(self):
        return self.held.pop() if self.held else -1

    def size(self):
        return len(self.held)


class TakesTheFirst(Stack):
    def pop(self):
        return self.held.pop(0) if self.held else -1


class PushesBelow(Stack):
    def push(self, item: int):
        self.held.insert(0, item)


class Turned(PushesBelow):  # right: both ends of it changed
    def pop(self):
        return self.held.pop(0) if self.held else -1


class CountsOneLess(Stack):
    def size(self):
        return max(len(self.held) - 1, 0)


class Registry:
    def __init__(self):
        self.held = {}

    def register(self, name: str, value: int):
        self.held[name] = value

    def get(self, name: str):
        return self.held.get(name, 0)

    def names(self):
        return sorted(self.held)


class KeepsTheFirst(Registry):
    def register(self, name: str, value: int):
        self.held.setdefault(name, value)


class NamesAsTheyCame(Registry):
    def names(self):
        return list(self.held)


class Account:
    def __init__(self):
        self.held = 0

    def deposit(self, amount: int):
        if amount > 0:
            self.held += amount

    def withdraw(self, amount: int):
        if amount > self.held:
            return False
        self.held -= amount
        return True

    def balance(self):
        return self.held


class NeverTheLast(Account):
    def withdraw(self, amount: int):
        return amount != self.held and super().withdraw(amount)


class ForgetsWhatItHeld(Account):
    def deposit(self, amount: int):
        if amount > 0:
            self.held = amount


class Cache:
    def __init__(self, room: int = 2):
        self.room, self.held = room, {}

    def put(self, key: str, value: int):
        self.held.pop(key, None)
        self.held[key] = value
        while len(self.held) > self.room:
            self.held.pop(next(iter(self.held)))

    def get(self, key: str):
        return self.held.get(key, -1)


class ForgetsTheNewest(Cache):
    def put(self, key: str, value: int):
        self.held.pop(key, None)
        self.held[key] = value
        while len(self.held) > self.room:
            self.held.popitem()


class NeverRefreshes(Cache):
    def put(self, key: str, value: int):
        self.held[key] = value
        while len(self.held) > self.room:
            self.held.pop(next(iter(self.held)))


class History:
    def __init__(self):
        self.done, self.undone = [], []

    def do(self, step: str):
        self.done.append(step)
        self.undone.clear()

    def undo(self):
        if not self.done:
            return ""
        self.undone.append(self.done.pop())
        return self.undone[-1]

    def redo(self):
        if not self.undone:
            return ""
        self.done.append(self.undone.pop())
        return self.done[-1]


class RedoesWhatIsGone(History):
    def do(self, step: str):
        self.done.append(step)


class SaysTheFirstUndone(History):
    def undo(self):
        said = super().undo()
        return self.undone[0] if said else said


TEXTS, NUMBERS = ["hello", "", "a", "Hello World"], [3, 0, 1, -1, 2]
ARGUMENTS = {"item": NUMBERS, "value": NUMBERS, "amount": NUMBERS, "name": TEXTS, "key": TEXTS, "step": TEXTS}


def methods_of(cls, changed):
    """The class's methods as engine._in_use describes them, from what they give and leave on an object of their own."""
    found = {}
    for name in [n for n in dir(cls) if n[0] != "_" and callable(getattr(cls, n))]:
        params = [{"name": p, "annotation": hint} for p, hint in getattr(cls, name).__annotations__.items()]
        rows = [[{"v": ARGUMENTS[p["name"]][(turn + i) % len(ARGUMENTS[p["name"]])]} for i, p in enumerate(params)]
                for turn in range(4 if params else 1)]
        said = []
        for row in rows:
            made = cls()
            before = repr(vars(made))
            said.append((getattr(made, name)(*(r["v"] for r in row)), repr(vars(made)) != before))
        found[name] = inuse.Method(rows, params, name in changed, any(fills for _, fills in said), any(gave is not None for gave, _ in said))
    return found


def ran(cls, run):
    made = cls(**{name: r["v"] for name, r in run["self"].items()})
    return [getattr(made, name)(*(r["v"] for r in row)) for name, row in run["steps"]]


def runs_of(before, after, changed, seed=0):
    objects = [{}, {"room": {"v": 1}}] if issubclass(before, Cache) else [{}]
    return inuse.runs(methods_of(before, changed), objects, random.Random(seed))


CHANGES = [  # the class before the change and after it, the changed methods, and how many calls show it at the least
    (Stack, TakesTheFirst, ["pop"], 3), (Stack, PushesBelow, ["push"], 3), (Stack, CountsOneLess, ["size"], 2),
    (Registry, KeepsTheFirst, ["register"], 3), (Registry, NamesAsTheyCame, ["names"], 3), (Account, NeverTheLast, ["withdraw"], 1),
    (Account, ForgetsWhatItHeld, ["deposit"], 3), (Cache, ForgetsTheNewest, ["put"], 3), (Cache, NeverRefreshes, ["put"], 5),
    (History, RedoesWhatIsGone, ["do"], 4), (History, SaysTheFirstUndone, ["undo"], 4)]


@pytest.mark.parametrize("before, after, changed, calls", CHANGES, ids=[after.__name__ for _, after, _, _ in CHANGES])
def test_the_runs_show_a_change_that_needs_a_filled_object(before, after, changed, calls):
    for seed in range(3):  # never by luck
        shown = []
        for run in runs_of(before, after, changed, seed):
            at = next((k for k, (a, b) in enumerate(zip(ran(before, run), ran(after, run))) if a != b), None)
            if at is not None:
                shown.append({"self": run["self"], "steps": run["steps"][:at + 1]})
        assert shown, "no run shows it"
        cut = [one for run in sorted(shown, key=lambda r: len(r["steps"]))[:5] for one in [*inuse.shorter(run), run]
               if ran(before, one)[-1] != ran(after, one)[-1]]
        assert min(len(one["steps"]) for one in cut) == calls, cut[0]


def test_a_rewrite_that_does_the_same_differs_in_no_run():
    assert [run for run in runs_of(Stack, Turned, ["push", "pop"]) if ran(Stack, run) != ran(Turned, run)] == []


def test_the_runs_are_the_same_each_time_no_two_alike_and_not_too_many():
    first, again = (runs_of(Cache, Cache, ["put"]) for _ in range(2))
    assert first == again and len({repr(run) for run in first}) == len(first)
    assert 300 < len(first) <= inuse.NEAR + inuse.FAR + inuse.DRAWN and max(len(run["steps"]) for run in first) <= inuse.LONG + inuse.ASKED
    assert all("put" in [name for name, _ in run["steps"]] or len(run["steps"]) == 1 for run in first)  # a changed one is in each


def test_a_large_class_gets_every_changed_method_tried_and_no_more_runs():
    plain = {"name": "n", "annotation": "int"}
    methods = {f"m{i}": inuse.Method([[{"v": n}] for n in range(12)], [plain], changed=i % 10 == 0) for i in range(60)}
    found = inuse.runs(methods, [{"v": None}], random.Random(1))
    assert len(found) == inuse.NEAR + inuse.FAR + inuse.DRAWN
    tried = {name for run in found if len(run["steps"]) > 1 for name, _ in run["steps"]}
    assert tried == set(methods)


def test_the_inputs_that_a_method_takes_turns_with_vary_every_argument():
    rows = [[{"v": price}, {"v": qty}] for qty in (1, 2, 5) for price in (3, 0, 7, 9)]  # the plainest first: a quantity of 1
    chosen = [[value["v"] for value in row] for row in inuse.varied(rows, 5)]
    assert chosen == [[3, 1], [0, 1], [3, 2], [7, 1], [3, 5]]
    assert inuse.varied([[]]) == [[]] and inuse.varied([]) == []
    same = [[{"v": 1}, {"v": n}] for n in range(3)]
    assert inuse.varied([*same, *same]) == same  # none twice, where the first argument has nothing else to be
    assert inuse.varied([[{"v": 1}], [{"v": True}]]) == [[{"v": 1}], [{"v": True}]]  # to Python they are equal


@pytest.mark.parametrize("shown, known, blamed", [
    ([(["put", "get"], {"put"})], set(), {"put": [0]}),
    ([(["bump", "label"], {"bump", "rate"})], {"rate"}, {}),  # label() calls rate(), which has its finding
    ([(["bump", "label"], {"bump", "rate"}), (["label"], {"rate"})], set(), {"rate": [1]}),  # rate() alone does it
    ([(["push", "pop"], {"push", "pop"}), (["push", "size"], {"push"})], set(), {"push": [1]}),
    ([(["push", "pop"], {"push", "pop"})], set(), {"pop": [0]}),  # whose answer differs
    ([(["push", "pop"], {"push", "pop"})], {"push"}, {"pop": [0]}),  # on what push() does as before, when called alone
    ([(["push", "size"], {"push", "pop"})], set(), {"push": [0]}),  # the last of them that was called
    ([(["size"], {"one", "two"})], set(), {"one": [0]}),
    ([(["push", "size"], set())], set(), {}),  # nothing that changed in this file ran
    ([(["push"], {"push"}), (["push", "size"], {"push"})], {"push"}, {})])
def test_a_run_blames_the_function_that_did_it(shown, known, blamed):
    assert inuse.blame(shown, known) == blamed


def test_what_a_cache_holds_is_the_classs_own_affair():
    assert all(map(inuse.its_own, ["_held", "__held", "cache", "page_cache", "cachedTotal", "memoized"]))
    assert not any(map(inuse.its_own, ["held", "memory", "memo", "balance"]))  # a payment's memo is what it says


def test_a_value_goes_where_one_of_its_name_or_its_type_is_taken_and_nowhere_else():
    key, other, count = ({"name": n, "annotation": a} for n, a in (("key", "str"), ("label", "str"), ("count", "int")))
    linked = inuse._linked([{"v": "b"}, {"v": 2}], [other, count], [key, count], [{"v": "a"}, {"v": 9}], "all")
    assert linked == [{"v": "a"}, {"v": 9}]
    assert inuse._linked([{"v": "b"}, {"v": 2}], [other, count], [key, count], [{"v": "a"}, {"v": 9}], 1) == [{"v": "b"}, {"v": 9}]
    assert inuse._linked([{"v": "b"}], [other], [count], [{"v": 9}], 0) == [{"v": "b"}]  # another type
    assert inuse._linked([{"v": "b"}, {"v": "c"}], [other, key], [key], [{"v": "a"}], 0) == [{"v": "b"}, {"v": "a"}]  # its name first
    guessed = {"name": "x", "annotation": ""}
    assert inuse._linked([{"v": "b"}], [guessed], [dict(guessed, name="y")], [{"v": "a"}], 0) == [{"v": "b"}]  # no type written: not known


def test_a_run_is_cut_to_every_shorter_one_that_ends_in_the_same_call():
    def cut(names):
        return ["".join(name for name, _ in run["steps"]) for run in inuse.shorter({"self": {}, "steps": [[name, []] for name in names]})]

    assert cut("abc") == ["c", "ac", "bc"] and cut("c") == []
    assert cut("abcd") == ["d", "ad", "bd", "cd", "abd", "acd", "bcd"]
    assert len(cut("abcdefghijklmnop")) == 800  # never each of the 32,767


# ------------------------------------------------ what the harness makes of them

class Shelf:
    def __init__(self, room: int = 2):
        self.room, self.held = room, []

    def put(self, item: int) -> None:
        if len(self.held) < self.room:
            self.held.append(item)

    @property
    def full(self) -> bool:
        return len(self.held) == self.room

    def clear(self) -> None:
        self.held.clear()


def shelf(*steps, **more):
    made = {"self": {"new": [__name__, "Shelf", {}]}, "steps": [[name, [{"v": one} for one in given]] for name, *given in steps]}
    return h.run_sequence(sys.modules[__name__], "Shelf", made, h.Watchdog(lambda: None), 2.0, **more)


def test_a_run_reads_properties_and_attributes_and_says_what_it_leaves():
    told = shelf(["put", 3], ["full"], ["put", 1], ["full"], [".held"], left=True)
    assert [step["r"] for step in told["steps"]] == [{"v": None}, {"v": False}, {"v": None}, {"v": True}, {"l": [{"v": 3}, {"v": 1}]}]
    assert oc.attributes(told["left"]) == {"room": {"v": 2}, "held": {"l": [{"v": 3}, {"v": 1}]}}
    assert "left" not in shelf(["put", 3]) and "left" not in shelf(["put", 3], ["gone"], left=True)  # it never got to the end
    assert shelf([".gone"])["steps"][0]["x"] == ["builtins", "AttributeError"]


def test_a_large_object_is_said_in_part(monkeypatch):
    whole = shelf(["put", 3], ["put", 1], left=True)["left"]
    monkeypatch.setattr(h, "LEFT", 4)
    part = shelf(["put", 3], ["put", 1], left=True)["left"]
    assert "'trunc': 'cut'" in repr(part) and part != whole and oc.same_value(part, whole)


def test_a_run_tells_which_lines_ran_as_the_object_was_made_and_after(monkeypatch):
    path, first = Shelf.put.__code__.co_filename, Shelf.put.__code__.co_firstlineno
    try:
        told = shelf(["put", 3], ["put", 1], ["put", 0], trace=path, only=range(first - 3, first + 4))
        assert told["lines"] == [first - 2, first + 1, first + 2] and all("lines" not in step for step in told["steps"])
        assert shelf(["clear"], trace=path, only=range(first, first + 4))["lines"] == []
    finally:
        h.LineTrace.release()


def test_a_method_fills_its_object_where_a_call_leaves_it_otherwise():
    def fills(name, *rows):
        target = h.resolve_target(sys.modules[__name__], f"Shelf.{name}")
        calls = [[{"new": [__name__, "Shelf", {}]}, *({"v": one} for one in row)] for row in rows]
        return h._fills(calls, [h.call_once(target, row, h.Watchdog(lambda: None), 2.0) for row in calls])

    assert fills("put", [3]) and not fills("clear", []) and not fills("full", [])
    assert h._fills([], []) is False and h._fills([[{"v": 1}]], [None]) is False


# ------------------------------------------------ what the engine asks for

SHOP = """import functools


class Base:
    def open(self):
        pass

    def total(self):
        pass

    @staticmethod
    def rates():
        pass


class Cart(Base, Elsewhere):
    def add(self, item):
        pass

    def total(self):
        pass

    @functools.cached_property
    def size(self):
        pass

    @property
    def owner(self):
        pass

    @owner.setter
    def owner(self, name):
        pass

    @log(level=1)
    async def send(self):
        pass

    @classmethod
    def empty(cls):
        pass

    def __len__(self):
        pass

    def __enter__(self):
        pass

    def _count(self):
        pass
"""


def test_a_run_uses_what_the_class_offers_its_callers(tmp_path):
    (tmp_path / "shop.py").write_text(SHOP, encoding="utf-8")
    asked = engine._Run._public_methods(SimpleNamespace(root=tmp_path), "shop.py", "Cart")
    assert asked == ["add", "total", "size", "owner", "send", "__len__", "open"]
    assert engine._Run._public_methods(SimpleNamespace(root=tmp_path), "gone.py", "Cart") == []


def test_the_inputs_of_a_method_for_runs_of_calls_are_plain_and_varied_ones_it_took():
    params = [{"name": "self"}, {"name": "item", "annotation": "int"}]
    rows = [[{"v": "shelf"}, {"v": n}] for n in (3, 0, -1, 44, 3)]
    ok, raised, hung = {"k": "ok", "r": {"v": None}}, {"k": "raise", "x": ["builtins", "TypeError"], "msg": ""}, {"k": "timeout"}
    entry = {"inputs": rows, "outcomes": [raised, ok, raised, hung, ok], "declared": True, "fills": False}
    step = engine._step({"params": params}, entry, range(5))
    assert [row[0]["v"] for row in step.method.rows] == [3, 0, -1] and step.method.params == params[1:]
    assert step.method.gives and not step.method.fills and not step.method.changed and step.objects[0] == {"v": "shelf"}
    guessed = engine._step({"params": params}, dict(entry, declared=False), range(4), changed=True)
    assert [row[0]["v"] for row in guessed.method.rows] == [0, 3, -1] and guessed.method.changed  # one it returned on first
    assert engine._step({"params": params}, dict(entry, outcomes=[ok] * 5), range(5)).method.gives is False
    assert engine._step({"params": params}, entry, [3]) is None  # it took none of them


# ------------------------------------------------ whole checks

HEAD = "from typing import Dict, List\n\n\n"
STACK = HEAD + """class Stack:
    def __init__(self) -> None:
        self._held: List[int] = []

    def push(self, item: int) -> None:
        self._held.append(item)

    def pop(self) -> int:
        return self._held.pop() if self._held else -1


class Account:
    def __init__(self) -> None:
        self.balance = 0

    def deposit(self, amount: int) -> None:
        self.balance += amount


class Names:
    def __init__(self) -> None:
        self._held: Dict[str, int] = {}

    def add(self, name: str) -> None:
        self._held[name] = self._held.get(name, 0) + 1

    @property
    def every(self) -> List[str]:
        return sorted(self._held)

    def __len__(self) -> int:
        return len(self._held)
"""


def test_a_change_that_only_a_filled_object_shows_is_proven_by_the_calls_that_fill_it(make_repo):
    new = STACK.replace("self._held.pop() if", "self._held.pop(0) if").replace("self.balance += amount", "self.balance = amount")
    new = new.replace("return sorted(self._held)", "return list(self._held)").replace("return len(self._held)", "return sum(self._held.values())")
    repo = make_repo({"shop.py": STACK}, {"shop.py": new})
    result = check(Options(path=str(repo), python=sys.executable, jobs=2, mutants=False))
    found = {finding.function: finding for finding in result.findings}
    assert {name: finding.call for name, finding in found.items()} == {
        "shop.Stack.pop": "obj = Stack(); obj.push(3); obj.push(0); obj.pop()",
        "shop.Account.deposit": "obj = Account(); obj.deposit(3); obj.deposit(0); obj.balance",
        "shop.Names.every": "obj = Names(); obj.add('hello'); obj.add(''); obj.every",
        "shop.Names.__len__": "obj = Names(); obj.add('hello'); obj.add('hello'); len(obj)"}
    assert all("alone" in dict(finding.facts) and finding.checked.startswith("fails on your code (2 fresh runs), passes on") for finding in found.values())
    assert "    obj.push(3)\n    obj.push(0)\n    assert obj.pop() == 0\n" in found["shop.Stack.pop"].test_source


def test_a_class_that_holds_its_things_the_other_way_round_does_what_it_did(make_repo):
    new = STACK.replace("self._held.append(item)", "self._held.insert(0, item)").replace("self._held.pop() if", "self._held.pop(0) if")
    new = new.replace("self.balance += amount", "self.balance = self.balance + amount")
    repo = make_repo({"shop.py": STACK}, {"shop.py": new})
    result = check(Options(path=str(repo), python=sys.executable, jobs=2, mutants=False))
    assert result.findings == [] and result.stats.functions == 3, [(f.function, f.call, f.actual) for f in result.findings]
    assert result.stats.phases.get("sequences", 0) > 0
