"""What a JavaScript call leaves in what it is handed, tells its callbacks, and gives inside objects of your classes.

Found on 26 December 2026: `addItem(cart, item)` gives nothing back, and that was all llmproof looked at. An item added at the wrong end, a
callback that is told something else, a sort that now sorts the caller's own list: none of it showed. Nor did what stands inside an object
of a class, as no test could write one.
"""

from __future__ import annotations

import sys

import pytest

from llmproof import jsapart, jsengine, report
from llmproof.engine import Options, check

NODE, WHY = jsengine.find_node(None)
needs_node = pytest.mark.skipif(NODE is None, reason=f"needs Node 22.18 or later: {WHY}")

CART = '''export interface Cart {
  items: string[];
  total: number;
}

export function addItem(cart: Cart, item: string, price: number): void {
  cart.items.push(item);
  cart.total += price;
}
'''
RANKED = "export function ranked(scores: number[]): number[] {\n  return [...scores].sort((a, b) => b - a);\n}\n"
COUNTS = '''export function count(words: string[], seen: Map<string, number>): void {
  for (const word of words) {
    seen.set(word, (seen.get(word) ?? 0) + 1);
  }
}
'''
STOCK = '''export class Stock {
  left: number;
  constructor(left: number) {
    this.left = left;
  }
  take(count: number): void {
    this.left -= count;
  }
}
'''
EACH = "export function each(items: string[], tell: (item: string, at: number) => void): void {\n  items.forEach((item, at) => tell(item, at));\n}\n"
SAVE = '''export function save(name: string, onDone: (name: string) => void): void {
  if (!name) {
    onDone('nobody');
    return;
  }
  onDone(name.trim());
}
'''
LOAD = "export function load(id: string, options: { onError: (why: string) => void }): void {\n  if (!id) options.onError('no id');\n}\n"
PAY = '''export interface Order {
  id: number;
  paid: boolean;
}

export async function pay(order: Order): Promise<void> {
  await Promise.resolve();
  order.paid = true;
}
'''
PRICE = '''export class Price {
  amount: number;
  currency: string;
  constructor(amount: number, currency = 'EUR') {
    this.amount = amount;
    this.currency = currency;
  }
}

export function priced(units: number): Price {
  return new Price(units * 2);
}

export function lines(units: number[]): Price[] {
  return units.map((n) => new Price(n));
}

export function table(names: string[]): Map<string, Price> {
  return new Map(names.map((name) => [name, new Price(name.length)]));
}
'''
TILL = '''export class Till {
  cash: number;
  constructor(cash: number) {
    this.cash = cash;
  }
  get euros(): number {
    return this.cash / 100;
  }
}

export function till(cash: number): Till {
  return new Till(cash);
}
'''
LINK = "export function link(id: number): URL {\n  return new URL(`/shop/${id}`, 'https://example.com');\n}\n"
CHECKED = ("export function checked(count: number) {\n"
           "  return count > 10 ? { ok: false, error: new Error('too many') } : { ok: true, error: null };\n}\n")
PAGES = "export function* pages(count: number): Generator<number> {\n  for (let page = 1; page <= count; page += 1) yield page;\n}\n"
STREAM = "export async function* stream(count: number): AsyncGenerator<string> {\n  for (let page = 1; page <= count; page += 1) yield `page ${page}`;\n}\n"
IDS = "export function* ids(first: number): Generator<number> {\n  for (let id = first; ; id += 1) yield id;\n}\n"
TICKS = "export async function* ticks(first: number): AsyncGenerator<string> {\n  for (let tick = first; ; tick += 1) yield `tick ${tick}`;\n}\n"
LINES = "export class Line {\n  at: number;\n  constructor(at: number) {\n    this.at = at;\n  }\n}\n\nexport function* lines(first: number): Generator<Line> {\n" \
        "  for (let at = first; ; at += 1) yield new Line(at);\n}\n"
STAMP = '''export interface Order {
  id: number;
  savedAt: number;
}

export function stamp(order: Order): number {
  order.savedAt = performance.now();
  return order.id * 2;
}
'''


def _checked(make_repo, was: str, becomes: str, **extra):
    repo = make_repo({"package.json": '{"name": "shop", "type": "module"}\n', "src/shop.ts": was}, {"src/shop.ts": becomes})
    return check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False, **extra))


@needs_node
@pytest.mark.parametrize("was, old, new, lines, before, now", [
    (CART, "cart.items.push(item)", "cart.items.unshift(item)",
     ['addItem(cart, ', "assert.deepStrictEqual(cart.items, ["], "and left cart.items = [", "and left cart.items = ["),
    (CART, "  cart.total += price;\n", "", ["addItem(cart, ", "assert.deepStrictEqual(cart.total, "], "and left cart.total = ", "and left cart.total = "),
    (RANKED, "[...scores].sort", "scores.sort", ["assert.deepStrictEqual(scores, ["], "and left scores = [", "and left scores = ["),
    (COUNTS, "(seen.get(word) ?? 0) + 1", "1", ["count([", "assert.deepStrictEqual(seen, new Map(["], "and left seen = new Map([", "and left seen = new Map(["),
    (STOCK, "this.left -= count", "this.left = count", ["const stock = new Stock(", "stock.take(", "assert.deepStrictEqual(stock.left, "],
     "and left stock.left = ", "and left stock.left = "),
    (EACH, "tell(item, at)", "tell(item, at + 1)", ["const told = [];", "told.push(args);", "assert.deepStrictEqual(told, [["],
     "and called tell(", "and called tell("),
    (SAVE, "    onDone('nobody');\n", "", ['save("", ', 'assert.deepStrictEqual(told, [["nobody"]]);'], 'and called onDone("nobody")', "and never called onDone"),
    (LOAD, "'no id'", "'nothing'", ['load("", {"onError": ', 'assert.deepStrictEqual(told, [["no id"]]);'],
     'and called options.onError("no id")', 'and called options.onError("nothing")'),
    (PAY, "  order.paid = true;\n", "  order.paid = order.id > 100;\n", ["await pay(order);", "assert.deepStrictEqual(order.paid, true);"],
     "and left order.paid = true", "and left order.paid = false"),
    (PRICE, "units * 2", "units * 3", ["const result = priced(", "assert.deepStrictEqual(result.amount, "], "returned a Price with amount ", "returned a Price with amount "),
    (PRICE, "new Price(n))", "new Price(n, 'USD'))", ["const result = lines([", 'assert.deepStrictEqual(result[0].currency, "EUR");'],
     'returned an array with [0].currency "EUR"', 'returned an array with [0].currency "USD"'),
    (PRICE, "name.length", "name.length + 1", ["const result = table([", "assert.deepStrictEqual(result.get("], "returned a Map with get(", "returned a Map with get("),
    (TILL, "this.cash / 100", "this.cash / 10", ["assert.deepStrictEqual(result.euros, "], "returned a Till with euros ", "returned a Till with euros "),
    (LINK, "/shop/", "/store/", ['assert.deepStrictEqual(result.href, "https://example.com/shop/'], "returned a URL with href ", "returned a URL with href "),
    (CHECKED, "too many", "too few", ['assert.deepStrictEqual(result.error.message, "too many");'],
     'returned an object with error.message "too many"', 'returned an object with error.message "too few"'),
    (PAGES, "page <= count", "page < count", ["assert.deepStrictEqual([...pages("], "gave [1", "gave []"),
    (STREAM, "`page ${page}`", "`page${page}`", ["assert.deepStrictEqual(await Array.fromAsync(stream("], 'gave ["page 1"', 'gave ["page1"'),
], ids=["order", "gone", "sorted", "map", "its object", "callback", "never called", "callback inside", "promise", "object", "in an array", "in a map",
        "getter", "URL", "error", "generator", "async generator"])
def test_what_a_call_changes_tells_or_gives_inside_an_object_is_proven(make_repo, was, old, new, lines, before, now):
    assert was.count(old) == 1
    result = _checked(make_repo, was, was.replace(old, new))
    assert result.verdict == "proven", report.text(result)
    finding = result.findings[0]
    for line in lines:
        assert line in finding.test_source, finding.test_source
    facts = dict(tuple(fact) for fact in finding.facts)
    assert before in facts["before"] and now in facts["now"], facts


@needs_node
@pytest.mark.parametrize("was, old, new, lines, before, now", [
    (IDS, "id = first", "id = first + 1", ["const result = [];", "for (const item of ids(1)) if (result.push(item) === 1) break;", "assert.deepStrictEqual(result, [1]);"],
     "gave [1, ...]", "gave [2, ...]"),
    (IDS, "yield id", "yield id > first + 2 ? 0 : id", ["if (result.push(item) === 4) break;", "assert.deepStrictEqual(result, [1, 2, 3, 4]);"],
     "gave [1, 2, 3, 4, ...]", "gave [1, 2, 3, 0, ...]"),
    (IDS, "; ;", "; id < first + 2;", ["if (result.push(item) === 3) break;", "assert.deepStrictEqual(result, [1, 2, 3]);"], "gave [1, 2, 3, ...]", "gave [1, 2]"),
    (IDS.replace("; ;", "; id < first + 2;"), "; id < first + 2;", "; ;", ["if (result.push(item) === 3) break;", "assert.deepStrictEqual(result, [1, 2]);"],
     "gave [1, 2]", "gave [1, 2, 3, ...]"),
    (IDS, "yield id", "yield id > first + 30 ? 0 : id", ["if (result.push(item) === 32) break;", "assert.deepStrictEqual(result[31], 32);"],
     "gave [1, 2, ..., 32, ...]", "gave [1, 2, ..., 0, ...]"),
    (TICKS, "`tick ${tick}`", "`tick${tick}`", ["for await (const item of ticks(1)) if (result.push(item) === 1) break;", 'assert.deepStrictEqual(result, ["tick 1"]);'],
     'gave ["tick 1", ...]', 'gave ["tick1", ...]'),
    (LINES, "new Line(at)", "new Line(at * 2)", ["if (result.push(item) === 1) break;", "assert.deepStrictEqual(result[0].at, 1);"],
     "gave an array with [0].at 1", "gave an array with [0].at 2"),
    (IDS, "  for (", "  if (first < 0) throw new RangeError('no');\n  for (", ["{ let left = 201; for (const item of ids(-1)) if (!--left) break; }"], "gave [-1, 0, 1, ...]", "threw RangeError"),
    (IDS.replace("  for (", "  if (first < 0) throw new RangeError('no');\n  for ("), "  if (first < 0) throw new RangeError('no');\n", "",
     ["assert.throws(() => { let left = 201; for (const item of ids(-1)) if (!--left) break; }, { name: \"RangeError\" });"], "threw RangeError: no", "gave [-1, 0, 1, ...]"),
], ids=["first", "fourth", "ends", "goes on", "far", "async", "objects", "error", "no error"])
def test_of_a_generator_that_goes_on_for_ever_a_test_takes_as_many_as_show_the_difference(make_repo, was, old, new, lines, before, now):
    # Spread into an array, as one that ends is, it would fill the memory of whoever runs the test
    assert was.count(old) == 1
    result = _checked(make_repo, was, was.replace(old, new))
    assert result.verdict == "proven", report.text(result)
    finding = result.findings[0]
    assert "[...ids" not in finding.test_source and "fromAsync" not in finding.test_source
    for line in lines:
        assert line in finding.test_source, finding.test_source
    facts = dict(tuple(fact) for fact in finding.facts)
    assert facts["before"] == before and facts["now"].startswith(now), facts


@needs_node
def test_an_old_version_that_differs_from_call_to_call_is_compared_with_nothing(make_repo):
    # Only the new version was called twice, so what chance gave the old one read as a change
    dice = "export function pick(count: number): number {\n  return count + Math.random();\n}\n"
    result = _checked(make_repo, dice, dice.replace("Math.random()", "1"))
    assert result.verdict == "held" and result.stats.functions == 0, report.text(result)
    assert any("its old version gives different results for the same input" in note for note in result.notes), result.notes


@needs_node
@pytest.mark.parametrize("was, becomes", [
    (CART, CART.replace("cart.items.push(item);\n  cart.total += price;", "cart.total = cart.total + price;\n  cart.items = [...cart.items, item];")),
    (PRICE, PRICE.replace("  currency: string;\n", "  currency: string;\n  note = '';\n")),  # an attribute more
    (STOCK, STOCK.replace("  left: number;\n", "  left: number;\n  _last = 0;\n").replace("-= count;\n", "-= count;\n    this._last = count;\n")),
    (TILL, TILL.replace("  cash: number;\n  constructor(cash: number) {\n    this.cash = cash;\n  }\n",
                        "  cents: number[];\n  constructor(cash: number) {\n    this.cents = [cash];\n  }\n  get cash(): number {\n    return this.cents[0];\n  }\n")),
    ("export function each(items: string[], tell: (item: string) => void): void {\n  items.forEach((item) => tell(item));\n}\n",
     "export function each(items: string[], tell: (item: string) => void): void {\n  items.forEach(tell);\n}\n"),  # which passes two values more
    (RANKED, RANKED.replace("[...scores].sort((a, b) => b - a)", "scores.slice().sort((a, b) => b - a)")),
    (LINK, LINK.replace("new URL(`/shop/${id}`, 'https://example.com')", "new URL(`https://example.com/shop/${id}`)")),
    (PAGES, PAGES.replace("  for (let page = 1; page <= count; page += 1) yield page;\n", "  let page = 1;\n  while (page <= count) {\n    yield page;\n    page += 1;\n  }\n")),
    (IDS, IDS.replace("for (let id = first; ; id += 1) yield id;", "let id = first;\n  while (true) yield id++;")),
], ids=["same in the end", "attribute more", "private", "field that became a getter", "more arguments", "copy", "URL", "generator", "endless generator"])
def test_what_comes_to_the_same_is_held(make_repo, was, becomes):
    assert was != becomes
    result = _checked(make_repo, was, becomes)
    assert result.verdict == "held" and result.stats.functions, report.text(result)


@needs_node
def test_what_a_call_leaves_that_differs_each_time_is_said_and_what_it_gives_still_compared(make_repo):
    held = _checked(make_repo, STAMP, STAMP.replace("order.id * 2", "order.id + order.id"))
    assert held.verdict == "held" and held.stats.functions == 1, report.text(held)
    assert any("what it leaves in its arguments differs from one call to the next with the same input" in note for note in held.notes), held.notes


@needs_node
def test_a_change_beside_a_stamp_is_still_proven(make_repo):
    result = _checked(make_repo, STAMP, STAMP.replace("order.id * 2", "order.id * 3"))
    assert result.verdict == "proven", report.text(result)
    assert "assert.deepStrictEqual(stamp(" in result.findings[0].test_source


# ------------------------------------------------ where two values differ

V1, V2 = {"v": 1}, {"v": 2}


def inst(name="Price", got=(), **held) -> dict:
    return {"inst": [name, [[key, value] for key, value in held.items()], *([[*map(list, got)]] if got else [])]}


@pytest.mark.parametrize("old, new, same", [
    (inst(amount=V1), inst(amount=V1), True),
    (inst(amount=V1), inst(amount=V2), False),
    (inst(amount=V1), inst(amount=V1, note=V1), True),  # one more takes nothing from it
    (inst(amount=V1, note=V1), inst(amount=V1), False),
    (inst(amount=V1), inst("Cost", amount=V1), False),
    (inst(amount=V1, _seen=V1), inst(amount=V1), True),  # its own affair
    (inst(amount=V1, _seen=V1), inst(amount=V1, _seen=V2), True),
    (inst(amount=V1), inst(got=[["amount", V1]]), True),  # a field that became a getter
    (inst(got=[["amount", V1]]), inst(amount=V2), False),
    ({"a": [inst(amount=V1)]}, {"a": [inst(amount=V1, note=V1)]}, True),
    ({"o": [["_id", V1]]}, {"o": [["_id", V2]]}, False),  # a plain object holds data, whatever its names
    ({"o": [["a", V1]]}, {"o": [["a", V1], ["b", V1]]}, False),
    ({"calls": [2, [[V1], [V2]]]}, {"calls": [2, [[V1], [V2]]]}, True),
    ({"calls": [2, [[V1], [V2]]]}, {"calls": [2, [[V1], [V1]]]}, False),
    ({"calls": [1, [[V1]]]}, {"calls": [2, [[V1], [V1]]]}, False),
    ({"calls": [1, [[V1]]]}, {"calls": [1, [[V1, V2]]]}, True),  # told more
    ({"calls": [1, [[V1, V2]]]}, {"calls": [1, [[V1]]]}, False),
    ({"calls": [1, [[V1]]]}, {"fn": "anonymous"}, False),
])
def test_an_object_is_compared_by_what_code_that_reads_it_finds(old, new, same):
    assert jsengine._same_value(jsengine._canon(old), jsengine._canon(new)) is same


@pytest.mark.parametrize("old, new, reads", [
    (inst(amount=V1, name=V1), inst(amount=V2, name=V1), [("result.amount", V1)]),
    ({"a": [inst(amount=V1), inst(amount=V1)]}, {"a": [inst(amount=V1), inst(amount=V2)]}, [("result[1].amount", V1)]),
    ({"a": [inst(amount=V1)]}, {"a": []}, [("result.length", V1)]),
    ({"o": [["line", inst(amount=V1)], ["a b", V1]]}, {"o": [["line", inst(amount=V2)], ["a b", V2]]}, [('result["a b"]', V1), ("result.line.amount", V1)]),
    ({"m": [[{"v": "tea"}, inst(amount=V1)]]}, {"m": [[{"v": "tea"}, inst(amount=V2)]]}, [('result.get("tea").amount', V1)]),
    ({"m": [[{"v": "tea"}, inst(amount=V1)]]}, {"m": []}, [("result.size", V1)]),
    ({"s": [inst(amount=V1)]}, {"s": [inst(amount=V2)]}, [("[...result][0].amount", V1)]),
    ({"err": ["Error", "too many"]}, {"err": ["Error", "too few"]}, [("result.message", {"v": "too many"})]),
    ({"err": ["Error", "too many"]}, {"err": ["RangeError", "too many"]}, [("result.name", {"v": "Error"})]),
    (inst(amount=V1), inst("Cost", amount=V1), [("result.constructor.name", {"v": "Price"})]),
    (inst(amount=V1, _seen=V1), inst(note=V2), [("result.amount", V1)]),
    (inst(got=[["euros", V1]], cash=V1), inst(got=[["euros", V2]], cash=V1), [("result.euros", V1)]),
    (inst(amount=V1, at=V1, by=V1, to=V1), inst(amount=V2, at=V2, by=V2, to=V2), [("result.amount", V1), ("result.at", V1), ("result.by", V1)]),
    ({"o": [["then", {"fn": "go"}], ["n", V1]]}, {"o": [["then", {"fn": "come"}], ["n", V2]]}, [("result.n", V1)]),  # one of them can be written
    (inst(amount=V1), {"u": 1}, [("result?.constructor?.name", {"v": "Price"})]),  # nothing in its place: a test must fail, not end in an error
    ({"o": [["line", inst(amount=V1)], ["n", V2]]}, {"v": None}, [("result?.n", V2)]),
    ({"a": [inst(amount=V1)]}, {"u": 1}, [("result?.length", V1)]),
], ids=["attribute", "in an array", "fewer", "in an object", "in a map", "fewer in a map", "in a set", "an error's text", "another error", "another class",
        "gone", "getter", "three at most", "what can't be written", "no object", "null", "no array"])
def test_a_test_reads_what_differs_where_it_stands(old, new, reads):
    assert [(place.read("result"), place.mine) for place in jsapart.shown(old, new)] == reads


@pytest.mark.parametrize("old, new, before, now", [
    (V1, V2, "1", "2"),
    (inst(amount=V1), inst(amount=V2), "a Price with amount 1", "a Price with amount 2"),
    (inst("Order", id=V1), inst("Order", id=V2), "an Order with id 1", "an Order with id 2"),
    (inst(amount=V1), inst("Cost", amount=V1), "a Price", "a Cost"),
    (inst(amount=V1), inst(), "a Price with amount 1", "a Price with amount undefined"),
    ({"a": [inst(amount=V1)]}, {"a": []}, "an array with length 1", "an array with length 0"),
    (inst(amount=V1), {"u": 1}, "a Price", "undefined"),
    (inst("User", id=V1), inst("Unknown", id=V1), "a User", "an Unknown"),
    (inst("URL", href=V1), inst("URL", href=V2), "a URL with href 1", "a URL with href 2"),
])
def test_two_values_are_worded_by_what_differs(old, new, before, now):
    assert jsapart.said(old, new) == (before, now)
