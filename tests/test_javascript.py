"""JavaScript and TypeScript: the same proof as for Python, run in the project's own Node."""

from __future__ import annotations

import subprocess
import sys

import pytest

from llmproof import jsengine
from llmproof.engine import Options, check

NODE, WHY = jsengine.find_node(None)
needs_node = pytest.mark.skipif(NODE is None, reason=f"needs Node 22.18 or later: {WHY}")

PRICE = ("export function bulkPrice(unit: number, quantity: number): number {\n"
         "  if (quantity > 10) {\n    return unit * quantity * 0.9;\n  }\n  return unit * quantity;\n}\n")


def _check(repo, **extra):
    return check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False, **extra))


@pytest.mark.parametrize("path, language", [("src/price.ts", "JavaScript and TypeScript"), ("price.go", "Go")])
def test_a_check_of_javascript_typescript_or_go_says_it_is_a_preview(make_repo, path, language):
    # The owner's rule (16 November): until the public real-repositories run shows each with no false alarm,
    # JavaScript, TypeScript and Go are a preview, in the README and in what a check says.
    source = PRICE if path.endswith(".ts") else ("package price\n\nfunc Bulk(q int) int {\n\tif q > 10 {\n"
                                                  "\t\treturn q * 9\n\t}\n\treturn q * 10\n}\n")
    repo = make_repo({path: source}, {path: source.replace("> 10", ">= 10")})
    notes = _check(repo).notes
    assert any(n.startswith(f"{language} checks are a preview") for n in notes), notes
    python = make_repo({"calc.py": "def f(x: int) -> int:\n    return x\n"},
                       {"calc.py": "def f(x: int) -> int:\n    return x + 1\n"}, name="python")
    assert not any("preview" in n for n in _check(python).notes)


@needs_node
def test_a_typescript_behaviour_change_is_proven_with_a_node_test(make_repo):
    repo = make_repo({"src/price.ts": PRICE}, {"src/price.ts": PRICE.replace("quantity > 10", "quantity >= 10")})
    result = _check(repo)
    assert result.verdict == "proven", result.notes
    finding, = result.findings
    assert (finding.kind, finding.function) == ("changed", "src/price.ts:bulkPrice")
    assert finding.call.startswith("bulkPrice(") and finding.call.endswith(", 10)")  # the boundary the code names
    assert finding.test_file.endswith(".test.mjs") and "passes on" in finding.checked
    run = subprocess.run([NODE, "--import", "./.llmproof/findings/llmproof-resolve.mjs", "--test", finding.test_file],
                         cwd=str(repo), capture_output=True, text=True, timeout=120)
    assert run.returncode == 1, run.stdout[-800:]  # it fails on the new code, as the report says


@pytest.mark.parametrize("old, new", [(True, 1), (False, 0), ({"a": [{"v": True}]}, {"a": [{"v": 1}]})])
def test_true_is_not_1_nor_false_0_as_javascript_compares_them(old, new):
    # Found while testing jsengine (G4): Python's True == 1 decided, so a function that returned 1 where it had returned
    # true counted as unchanged. JavaScript's deepStrictEqual, which the proof uses, tells them apart.
    def ok(value):
        return {"k": "ok", "r": value if isinstance(value, dict) else {"v": value}}

    assert jsengine.same_outcome(ok(old), ok(new)) is False
    assert jsengine.same_outcome(ok(old), ok(old)) is True and jsengine.same_outcome(ok({"v": 1}), ok({"v": 1.0})) is True


@needs_node
def test_a_function_that_now_returns_1_where_it_returned_true_is_proven(make_repo):
    old = "export function isAdult(age: number): boolean | number {\n  return age >= 18;\n}\n"
    new = "export function isAdult(age: number): boolean | number {\n  return age >= 18 ? 1 : false;\n}\n"
    result = _check(make_repo({"src/age.ts": old}, {"src/age.ts": new}))
    assert [(f.kind, f.function) for f in result.findings] == [("changed", "src/age.ts:isAdult")], result.notes
    assert "true" in result.findings[0].expected and "1" in result.findings[0].actual


@needs_node
def test_a_change_the_intent_names_is_listed_not_counted(make_repo):
    repo = make_repo({"src/price.ts": PRICE}, {"src/price.ts": PRICE.replace("quantity > 10", "quantity >= 10")})
    result = _check(repo, intent="bulkPrice: give the bulk discount from 10 items, not 11")
    assert [i["function"] for i in result.intended] == ["src/price.ts:bulkPrice"] and not result.findings


@needs_node
def test_a_refactor_that_keeps_behaviour_reports_nothing(make_repo):
    same = PRICE.replace("  return unit * quantity;\n}", "  const total = unit * quantity;\n  return total;\n}")
    result = _check(make_repo({"src/price.ts": PRICE}, {"src/price.ts": same}))
    assert result.verdict == "held" and result.stats.functions == 1 and result.stats.inputs > 0


@needs_node
def test_a_new_typed_function_that_crashes_is_proven_but_an_untyped_one_is_not_blamed(make_repo):
    typed = "export function initials(names: string[]): string {\n  return names.map((n) => n[0].toUpperCase()).join('');\n}\n"
    untyped = "export function initials(names) {\n  return names.map((n) => n[0].toUpperCase()).join('');\n}\n"
    repo = make_repo({"src/names.ts": "export const VERSION = 1;\n", "src/plain.js": "export const VERSION = 1;\n"},
                     {"src/names.ts": "export const VERSION = 1;\n" + typed,
                      "src/plain.js": "export const VERSION = 1;\n" + untyped})
    result = _check(repo)
    assert [(f.kind, f.function) for f in result.findings] == [("crash", "src/names.ts:initials")]
    assert result.findings[0].suspect["file"] == "src/names.ts" and "TypeError" in result.findings[0].actual


@needs_node
def test_commonjs_classes_and_extensionless_imports_are_followed(make_repo):
    cart = ("export class Cart {\n  rate: number;\n  constructor(rate: number) {\n    this.rate = rate;\n  }\n"
            "  total(prices: number[]): number {\n    return prices.reduce((a, b) => a + b, 0) * this.rate;\n  }\n}\n")
    calc = "import { RATE } from './util';\n\nexport function double(x: number): number {\n  return x * RATE;\n}\n"
    math = "function add(a, b) {\n  return a + b;\n}\nmodule.exports = { add };\n"
    repo = make_repo({"src/cart.ts": cart, "src/calc.ts": calc, "src/util.ts": "export const RATE = 2;\n",
                      "lib/math.cjs": math},
                     {"src/cart.ts": cart.replace("* this.rate;", "* this.rate + 1;"),
                      "src/calc.ts": calc.replace("x * RATE", "x * RATE + 1"), "lib/math.cjs": math.replace("a + b", "a - b")})
    result = _check(repo)
    assert sorted(f.function for f in result.findings) == ["lib/math.cjs:add", "src/calc.ts:double", "src/cart.ts:Cart#total"]
    cart_finding = next(f for f in result.findings if f.function.endswith("Cart#total"))
    assert cart_finding.call.startswith("new Cart(") and ".total([" in cart_finding.call


def test_literal_calls_in_tests_are_read_as_inputs():
    text = "expect(bulkPrice(2.5, 10, { vip: true, tags: ['a', \"b\"] }, -1n, undefined)).toBe(1)"
    at = text.index("bulkPrice(") + len("bulkPrice")
    assert jsengine.call_args(text, at) == [
        {"v": 2.5}, {"v": 10}, {"o": [["vip", {"v": True}], ["tags", {"a": [{"v": "a"}, {"v": "b"}]}]]},
        {"bi": "-1"}, {"u": 1}]
    assert jsengine.call_args("f(x, 1)", 1) is None  # a variable is not a literal


def test_typescript_types_become_inputs():
    params = jsengine.parse_params("unit: number, tags: readonly string[] = [], mode?: 'a' | 'b', ...rest: Date[]")
    assert [(p.name, p.type, p.optional, p.rest) for p in params] == [
        ("unit", "number", False, False), ("tags", "readonly string[]", True, False), ("mode", "'a' | 'b'", True, False),
        ("rest", "Date[]", False, True)]
    assert jsengine.candidates("'a' | 'b'", {}) == [{"v": "a"}, {"v": "b"}]
    assert jsengine.candidates("Customer", {}) is None  # an interface defined elsewhere: llmproof can't build one
    assert jsengine.candidates("{ id: number; name?: string }", {})[0] == {"o": [["id", {"v": 1}], ["name", {"v": "hello"}]]}
    assert jsengine.js_value({"o": [["a", {"a": [{"n": "NaN"}, {"bi": "7"}, {"u": 1}]}]]}) == '{"a": [NaN, 7n, undefined]}'


@pytest.mark.parametrize("literal, value", [
    ('"\\x41"', "A"), ('"\\u{1F600}"', "\U0001F600"), ("'a\\\nb'", "ab"), ("'a\\\r\nb'", "ab"), ('"\\u00e9"', "é"),
    ("'it\\'s'", "it's"), ('"\\q"', "q"), ("'a\\nb'", "a\nb"), ('"\\0"', "\0"), ("`plain`", "plain")])
def test_a_javascript_string_is_read_as_javascript_reads_it(literal, value):
    # Found while testing jsengine (G4): "\x41" was read as "x41", "\u{1F600}" as "u{1F600}", and a line continuation
    # kept its line break. The project's tests and defaults seed the inputs: a misread one is an input they never had.
    assert jsengine.parse_literal(literal) == {"v": value}


@pytest.mark.parametrize("literal", ['"\\101"', '"\\012"', '"\\8"', '"\\xZZ"', '"\\u12"', '"\\u{110000}"', "`a${b}`",
                                     "'open"])
def test_a_string_strict_javascript_rejects_or_computes_is_no_literal(literal):
    # Legacy octal escapes and malformed ones are errors in strict code; a template with a value in it is computed.
    assert jsengine.parse_literal(literal) is None


@pytest.mark.parametrize("literal, value", [
    ("[1, /* two */ 2, // three\n 3]", {"a": [{"v": 1}, {"v": 2}, {"v": 3}]}),
    ("{'quoted': 1, 2: true, plain: null}", {"o": [["quoted", {"v": 1}], ["2", {"v": True}], ["plain", {"v": None}]]}),
    ("1_000", {"v": 1000}), ("0x1F", {"v": 31}), ("-0x1F", {"v": -31}), ("-0", {"n": "-0"}), ("7n", {"bi": "7"}),
    (".5", {"v": 0.5}), ("1e3", {"v": 1000.0}), ("NaN", {"n": "NaN"}), ("-Infinity", {"n": "-Infinity"}),
    ("undefined", {"u": 1})])
def test_a_javascript_literal_is_read_as_its_value(literal, value):
    # G4: the literal reader's comments, keys and number forms, which no test's call or default had.
    assert jsengine.parse_literal(literal) == value


@pytest.mark.parametrize("text", ["{ a }", "[1 2]", "f(1)", "1 + 2", "0123", ""])
def test_what_is_not_a_literal_gives_no_value(text):
    # A variable ({ a } is shorthand for one), a call, a sum, a legacy octal number: llmproof doesn't guess them.
    assert jsengine.parse_literal(text) is None


def test_a_parameter_with_a_default_is_tried_without_it_and_with_others_of_its_kind():
    # G4: an untyped parameter's values come from its default: left out (so the default is used) first.
    assert jsengine._default_candidates("true") == [{"u": 1}, {"v": False}, {"v": True}]
    assert jsengine._default_candidates("10") == [{"u": 1}] + [{"v": n} for n in jsengine.NUMBERS]
    assert jsengine._default_candidates("'eur'") == [{"u": 1}] + [{"v": s} for s in jsengine.STRINGS]
    assert jsengine._default_candidates("[1]") == [{"u": 1}, {"a": [{"v": 1}]}]
    assert jsengine._default_candidates("rate") is None and jsengine._default_candidates(None) is None


@pytest.mark.parametrize("recipe", [{"n": "0; globalThis.owned = 1; 0"}, {"n": "nan"}, {"bi": "1; globalThis.owned = 1; 1"},
                                    {"bi": "1n"}, {"bi": ""}, {"a": [{"bi": "1 + owned"}]}])
def test_a_recorded_number_whose_text_is_not_a_number_never_reaches_a_proof(recipe):
    # T7, as aa23ae9 did for Python: the code under test runs in the Node process that records its results, so it
    # can make a number's or a BigInt's text say anything. A proof writes one only if it is what it says; otherwise
    # the finding is left out.
    with pytest.raises(jsengine.NotRenderable):
        jsengine.js_value(recipe)


@pytest.mark.parametrize("recipe, source", [
    ({"n": "NaN"}, "NaN"), ({"n": "-Infinity"}, "-Infinity"), ({"n": "-0"}, "-0"), ({"bi": "-12"}, "-12n"),
    ({"d": "Invalid Date"}, "new Date(NaN)"), ({"d": "2024-01-15T10:30:00.000Z"}, 'new Date("2024-01-15T10:30:00.000Z")'),
    ({"m": [[{"v": "k"}, {"v": 1}]]}, 'new Map([["k", 1]])'), ({"s": [{"v": True}]}, "new Set([true])"),
    ({"o": [["a b", {"u": 1}]]}, '{"a b": undefined}'), ({"v": 2.5}, "2.5"), ({"v": None}, "null"),
    ({"v": 'say "hi"'}, '"say \\"hi\\""')])
def test_each_recorded_value_is_written_as_javascript_source(recipe, source):
    # G4: the forms no test's proof had, each the JavaScript for the same value.
    assert jsengine.js_value(recipe) == source


def test_a_value_with_no_javascript_source_is_shown_by_what_it_is_and_kept_short():
    assert jsengine.js_text({"fn": "total"}) == "<function total>"
    assert jsengine.js_text({"inst": ["Cart", []]}) == "<Cart object>"
    assert jsengine.js_text({"err": ["TypeError", "x is undefined"]}) == "<TypeError: x is undefined>"
    assert jsengine.js_text({"sym": "s"}) == "<sym>"
    assert jsengine.js_text({"v": "x" * 100}, limit=20) == '"' + "x" * 16 + "..."
    assert [jsengine.present(s) for s in ("returned 81", "threw TypeError", "did not finish")] == [
        "returns 81", "throws TypeError", "did not finish"]


def test_order_javascript_ignores_is_ignored_and_order_it_keeps_is_kept():
    # deepStrictEqual ignores the order of an object's keys and a Set's or a Map's entries, never an array's.
    def ok(r):
        return {"k": "ok", "r": r}

    one, two = {"v": 1}, {"v": 2}
    assert jsengine.same_outcome(ok({"m": [[one, two], [two, one]]}), ok({"m": [[two, one], [one, two]]}))
    assert jsengine.same_outcome(ok({"inst": ["Cart", [["a", one], ["b", two]]]}),
                                 ok({"inst": ["Cart", [["b", two], ["a", one]]]}))
    assert jsengine.same_outcome(ok({"a": [one, two]}), ok({"a": [two, one]})) is False
    assert jsengine.same_outcome(ok({"v": 1}), ok({"u": 1})) is False  # a different kind of value
    assert jsengine.same_outcome({"k": "raise", "x": ["TypeError"]}, ok(one)) is False
    assert jsengine.same_outcome(None, ok(one)) is None  # not run: no verdict


def test_the_values_an_intent_can_name_are_found_anywhere_in_an_input():
    # An intent like "accept 0 as a quantity" names a value: llmproof looks for it in each input that changed.
    row = [{"v": 1}, {"a": [{"v": "eur"}, {"v": True}, {"v": None}]}, {"o": [["rate", {"v": 2.5}]]}]
    assert list(jsengine._scalars(row)) == [1, "eur", 2.5]  # not true or null, which no intent names by value


NULLS = [{"o": [["a", {"v": None}]]}, {"o": []}, {"o": [["a", {"v": None}], ["b", {"v": None}]]}]


@pytest.mark.parametrize("kind, values", [
    ("boolean", [{"v": True}, {"v": False}]), ("(boolean)", [{"v": True}, {"v": False}]), ("true", [{"v": True}]),
    ("false", [{"v": False}]), ("null", [{"v": None}]), ("undefined", [{"u": 1}]), ("void", [{"u": 1}]),
    ("42", [{"v": 42}]), ("-2.5", [{"v": -2.5}]), ('"vip"', [{"v": "vip"}]),
    ("bigint", [{"bi": "1"}, {"bi": "0"}, {"bi": "-1"}, {"bi": "9007199254740993"}]),  # one past exact Numbers
    ("Date", [{"d": "2024-01-15T10:30:00.000Z"}, {"d": "1970-01-01T00:00:00.000Z"}, {"d": "2000-02-29T23:59:59.000Z"}]),
    ("readonly boolean[]", [{"a": [{"v": True}]}, {"a": []}, {"a": [{"v": True}, {"v": False}]},
                            {"a": [{"v": False}, {"v": True}, {"v": False}]}]),
    ("ReadonlyArray<null>", [{"a": [{"v": None}]}, {"a": []}, {"a": [{"v": None}] * 2}, {"a": [{"v": None}] * 3}]),
    ("ReadonlySet<'a' | 'b'>", [{"s": [{"v": "a"}]}, {"s": []}, {"s": [{"v": "a"}, {"v": "b"}]}]),
    ("Record<string, null>", NULLS), ("{ [key: string]: null }", NULLS),
    ("[boolean, null]", [{"a": [{"v": True}, {"v": None}]}, {"a": [{"v": False}, {"v": None}]}]),
])
def test_each_typescript_type_gets_values_of_that_type(kind, values):
    # G4: the types no test gave a parameter. Each value is one the type allows, the typical one first.
    assert jsengine.candidates(kind, {}) == values


@pytest.mark.parametrize("kind", ["Customer | null", "Customer[]", "Set<Customer>", "Record<string, Customer>",
                                  "[number, Customer]", "boolean[][][][][]", " "])
def test_a_type_llmproof_cant_build_all_of_gets_no_values_never_a_guess(kind):
    # A part defined elsewhere (an interface, a class), or nested past what llmproof builds: the function is left
    # out with a note, never called with values its type doesn't allow.
    assert jsengine.candidates(kind, {}) is None
