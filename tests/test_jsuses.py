"""Which functions a JavaScript or TypeScript change is checked through: those it edits, and those that use what it alters.

Found on 24 December 2026: only added and edited lines inside an exported function counted. A change that deletes lines, a check
at the top of a function say, was "nothing to check", and so was one to a constant, an import, a class's field, or a function
the module keeps to itself. Python followed all of these.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from llmproof import jsengine, jsuses, report
from llmproof.engine import Options, check
from llmproof.gitdiff import ChangedFile

NODE, WHY = jsengine.find_node(None)
needs_node = pytest.mark.skipif(NODE is None, reason=f"needs Node 22.18 or later: {WHY}")


def _check(repo, **extra):
    return check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False, **extra))


SHIP = ("export function ship(weight: number): number {\n  if (weight <= 0) throw new Error('no weight');\n"
        "  return weight * 2;\n}\n")


@needs_node
def test_a_change_that_only_deletes_lines_is_checked(make_repo):
    new = SHIP.replace("  if (weight <= 0) throw new Error('no weight');\n", "")
    result = _check(make_repo({"src/ship.ts": SHIP}, {"src/ship.ts": new}))
    assert result.verdict == "proven" and result.changed == ["src/ship.ts:ship"], report.summary(result)
    assert result.findings[0].expected == "threw Error: no weight" and result.findings[0].checked


PRICE = """import { half } from './math.ts';

const RATE = 0.2;
const RATES: Record<string, number> = { usd: 1 };
RATES.eur = 1.1;
const CODES = [
  'new',
  'vip',
];

function round(x: number): number {
  return Math.floor(x);
}

// what is left to pay
const rest = (x: number) => round(x * 0.5) + 1;

export function total(x: number): number {
  return x + x * RATE;
}

export function rate(name: 'usd' | 'eur'): number {
  return RATES[name];
}

export const known = (code: 'new' | 'vip' | 'old'): boolean => CODES.includes(code);

export function toPay(x: number): number {
  return rest(x);
}

export function each(x: number): number {
  return half(x);
}

export class Cart {
  fee = 3;

  add(x: number): number {
    return x + this.fee;
  }

  static name2(x: number): number {
    return x;
  }
}
"""
MATHS = "export const half = (x: number) => x / 2;\nexport const third = (x: number) => x / 3;\n"


@needs_node
@pytest.mark.parametrize("old, new, function, uses", [
    ("RATE = 0.2", "RATE = 0.3", "total", "RATE"),
    ("eur = 1.1", "eur = 1.2", "rate", "RATES"),
    ("  'vip',\n", "", "known", "CODES"),  # a line that is gone
    ("Math.floor(x)", "Math.ceil(x)", "toPay", "rest"),  # through a function that uses the one that changed
    ("import { half }", "import { third as half }", "each", "half"),
    ("fee = 3", "fee = 4", "Cart#add", "Cart"),
])
def test_a_change_beside_the_functions_is_checked_through_those_that_use_it(make_repo, old, new, function, uses):
    repo = make_repo({"src/price.ts": PRICE, "src/math.ts": MATHS}, {"src/price.ts": PRICE.replace(old, new)})
    result = _check(repo)
    assert result.verdict == "proven", (report.summary(result), result.notes)
    assert [f.function for f in result.findings] == [f"src/price.ts:{function}"], [f.function for f in result.findings]
    assert dict(result.findings[0].facts)["uses"] == f"{uses}, which the change altered", result.findings[0].facts
    run = subprocess.run([NODE, *result.findings[0].command.split()[1:]], cwd=str(repo), capture_output=True, text=True, timeout=60)
    assert run.returncode == 1, run.stdout[-600:]


@needs_node
def test_a_task_that_names_what_changed_asked_for_what_it_does_to_the_functions_that_use_it(make_repo):
    repo = make_repo({"src/price.ts": PRICE, "src/math.ts": MATHS}, {"src/price.ts": PRICE.replace("RATE = 0.2", "RATE = 0.3")})
    result = _check(repo, intent="Raise RATE to 30 percent")
    assert result.verdict == "held" and [i["function"] for i in result.intended] == ["src/price.ts:total"], result.intended


@needs_node
def test_changed_code_that_nothing_llmproof_can_call_uses_is_named_as_not_checked(make_repo):
    old = "function greet(name: string): void {\n  console.log(`hello ${name}`);\n}\n\ngreet('Ann');\n"
    result = _check(make_repo({"src/main.ts": old}, {"src/main.ts": old.replace("hello", "goodbye")}))
    said = report.summary(result)
    assert result.verdict == "held" and said.startswith("HELD: nothing llmproof can check yet changed"), said
    assert any("src/main.ts" in note and "greet" in note for note in result.notes), result.notes


# ---- the parts of a module, by how it is laid out

def _reached(old, new, functions, lines=(), gone=()):
    return jsuses.reached(old, new, functions, ChangedFile("a.ts", "a.ts", set(lines), set(gone)))


def _callable(name, start, end, kind="function"):
    return {"name": name, "start": start, "end": end, "kind": kind}


def test_a_module_is_read_as_the_statements_that_start_where_a_line_does():
    found = jsuses.pieces(PRICE)
    assert [(p.start, p.end, sorted(p.names)) for p in found] == [
        (1, 1, ["half"]), (3, 3, ["RATE"]), (4, 4, ["RATES"]), (5, 5, ["RATES"]), (6, 9, ["CODES"]), (11, 13, ["round"]),
        (16, 16, ["rest"]), (18, 20, ["total"]), (22, 24, ["rate"]), (26, 26, ["known"]), (28, 30, ["toPay"]),
        (32, 34, ["each"]), (36, 46, ["Cart"])]


@pytest.mark.parametrize("text, names", [
    ("export const { a, b: c } = config;\n", ["a", "b", "c"]), ("let x = 1, y = 2;\n", ["x", "y"]),
    ("const [first, second] = pair;\n", ["first", "second"]), ("export default async function load() {\n  x();\n}\n", ["load"]),
    ("import React, { useState as state, type FC } from 'react';\n", ["React", "state"]),
    ("import * as maths from './maths';\n", ["maths"]), ("import type { Money } from './money';\n", []),
    ("import './styles.css';\n", []), ("export interface Money {\n  cents: number;\n}\n", []), ("type A = 'x' | 'y';\n", []),
    ("export { a, b };\n", []), ("module.exports = { a, b };\n", []), ("'use client';\n", []),
    ("@Injectable()\nexport class Shop {\n  x = 1;\n}\n", ["Shop"]), ("enum Colour {\n  Red,\n}\n", ["Colour"]),
])
def test_each_statement_gives_the_names_it_makes(text, names):
    found = jsuses.pieces(text)
    assert [sorted(p.names) for p in found] == [names], found


def test_a_comment_a_type_or_a_function_that_only_moved_reaches_nothing():
    functions = [_callable("total", 18, 20), _callable("toPay", 28, 30)]
    commented = PRICE.replace("// what is left to pay", "// what is left\n// to pay")
    assert _reached(PRICE, commented, functions, {15, 16}) == ({}, [])
    typed = PRICE + "\nexport type Code = 'new' | 'vip';\n"
    assert _reached(PRICE, typed, functions, {47, 48}) == ({}, [])
    parts = "function a() {\n  return 1;\n}\n", "export function b() {\n  return a();\n}\n"
    assert _reached("".join(parts), "".join(reversed(parts)), [_callable("b", 1, 3)], {4, 5, 6}, {3}) == ({}, [])


def test_a_name_the_change_took_away_reaches_the_functions_that_still_use_it():
    old = "const RATE = 2;\n\nexport function total(x) {\n  return x * RATE;\n}\n"
    assert _reached(old, old.partition("\n\n")[2], [_callable("total", 1, 3)], gone={0}) == ({"total": "RATE"}, [])


def test_a_constructor_that_uses_what_changed_reaches_every_method_of_its_class():
    old = ("const RATE = 2;\n\nexport class Till {\n  constructor() {\n    this.rate = RATE;\n  }\n\n  total(x) {\n    return x * this.rate;\n"
           "  }\n}\n")
    functions = [_callable("Till", 4, 6, "class"), _callable("Till.prototype.total", 8, 10, "method")]
    assert _reached(old, old.replace("RATE = 2", "RATE = 3"), functions, {1}) == (
        {"Till": "RATE", "Till.prototype.total": "RATE"}, [])
