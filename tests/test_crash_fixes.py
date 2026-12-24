"""A change that stops an accidental crash breaks nothing: the old version had no behaviour there to keep.

Found on 24 December 2026, in Python, JavaScript and TypeScript: average([]) divided by zero, the change returned 0.0 for an
empty list, and llmproof called that a change of behaviour, with a test that pins the crash. It says what the change fixed now,
and counts it as no proof.
"""

from __future__ import annotations

import sys

import pytest

from llmproof import callers, jsengine, report
from llmproof.engine import Options, check

NODE, WHY = jsengine.find_node(None)
needs_node = pytest.mark.skipif(NODE is None, reason=f"needs Node 22.18 or later: {WHY}")

AVERAGE = "def average(xs: list[float]) -> float:\n    return sum(xs) / len(xs)\n"
GUARDED = "def average(xs: list[float]) -> float:\n    if not xs:\n        return 0.0\n    return sum(xs) / len(xs)\n"
FIRST = "export function first(names: string[]): string {\n  return names[0].trim();\n}\n"
FIRST_GUARDED = "export function first(names: string[]): string {\n  return names.length ? names[0].trim() : '';\n}\n"


def _check(repo, **extra):
    return check(Options(path=str(repo), python=sys.executable, examples=40, mutants=False, **extra))


def _fixed(result):
    return [(i["call"], i["before"], i["now"]) for i in result.intended if i.get("fixed")]


@pytest.mark.parametrize("path, old, new, call, before, now", [
    ("shop.py", AVERAGE, GUARDED, "average([])", "raised ZeroDivisionError: division by zero", "returned 0.0"),
    ("shop.py", "from typing import Optional\n\n\ndef label(name: Optional[str]) -> str:\n    return name.strip()\n",
     "from typing import Optional\n\n\ndef label(name: Optional[str]) -> str:\n    return '' if name is None else name.strip()\n",
     "label(None)", "raised AttributeError: 'NoneType' object has no attribute 'strip'", "returned ''"),
    ("shop.py", "def first(names: list[str]) -> str:\n    return names[0]\n",
     "def first(names: list[str]) -> str:\n    if not names:\n        raise ValueError('no names given')\n    return names[0]\n",
     "first([])", "raised IndexError: list index out of range", "raised ValueError: no names given"),
    pytest.param("shop.ts", FIRST, FIRST_GUARDED, "first([])",
                 "threw TypeError: Cannot read properties of undefined (reading 'trim')", 'returned ""', marks=needs_node),
    pytest.param("shop.ts", "export function label(name: string | null): string {\n  return name!.trim();\n}\n",
                 "export function label(name: string | null): string {\n  if (name === null) throw new Error('no name');\n"
                 "  return name.trim();\n}\n", "label(null)", "threw TypeError: Cannot read properties of null (reading 'trim')",
                 "threw Error: no name", marks=needs_node),
])
def test_a_change_that_only_stops_a_crash_is_held_and_says_what_it_fixed(make_repo, path, old, new, call, before, now):
    repo = make_repo({path: old}, {path: new})
    result = _check(repo)
    assert result.verdict == "held" and not result.findings, [(f.kind, f.facts) for f in result.findings]
    assert _fixed(result) == [(call, before, now)]
    said = report.text(result)
    assert "Crashes this change fixes" in said and call in said and "the intent names" not in said, said
    assert "Crashes this change fixes" in report.markdown(result)
    assert _check(repo, strict=True).verdict == "proven"  # --strict counts every change of behaviour


@needs_node
def test_a_guard_added_to_code_without_types_is_no_change_and_claims_no_fix(make_repo):
    # Nothing says that null is something label() is given: the old version only ever threw on it.
    old = "export function label(user) {\n  return user.name;\n}\n"
    result = _check(make_repo({"shop.js": old}, {"shop.js": old.replace("user.name", "user?.name")}))
    assert result.verdict == "held" and result.stats.functions == 1 and not result.intended, result.intended


@needs_node
def test_a_check_dropped_from_code_without_types_is_still_a_change(make_repo):
    # Your code threw this error itself: that is what it does with such an input, whether or not a type says so.
    old = ("export function setAge(age) {\n  if (typeof age !== 'number') throw new TypeError('age must be a number');\n"
           "  return { age };\n}\n")
    new = "export function setAge(age) {\n  return { age };\n}\n"
    result = _check(make_repo({"shop.js": old}, {"shop.js": new}))
    assert result.verdict == "proven", result.notes
    assert result.findings[0].expected.startswith("threw TypeError: age must be a number"), result.findings[0].facts


def test_the_error_is_looked_for_where_your_code_calls_the_function(make_repo):
    repo = make_repo({"page.py": ""})

    def caught(text: str, *errors: str) -> bool:
        (repo / "page.py").write_text(text, encoding="utf-8")
        return callers.catches(repo, "average", set(errors))

    assert caught("with suppress(ZeroDivisionError):\n    shop.average([])\n", "ZeroDivisionError")
    assert not caught("with suppress(OSError):\n    shop.average([])\n", "ZeroDivisionError")
    assert not caught("average([])\ntry:\n    other([])\nexcept ZeroDivisionError:\n    pass\n", "ZeroDivisionError")
    assert not caught("try:\n    other([])\nexcept ZeroDivisionError:\n    average([])\n", "ZeroDivisionError")
    assert caught("async def f():\n    try:\n        return average([])\n    except:\n        pass\n", "IndexError")
    (repo / "page.py").write_text("", encoding="utf-8")
    (repo / "test_page.py").write_text("try:\n    average([])\nexcept IndexError:\n    pass\n", encoding="utf-8")
    assert not callers.catches(repo, "average", {"IndexError"})  # a test of yours that pins it fails, and is proven as such


SHOWN = ("from shop import average\n\n\ndef shown(xs: list[float]) -> str:\n    try:\n        return f'{average(xs):.1f}'\n"
         "    except %s:\n        return 'no data'\n")


@pytest.mark.parametrize("caught, kept", [("ZeroDivisionError", False), ("(ValueError, ArithmeticError)", False),
                                          ("Exception as exc", False), ("KeyError", True)])
def test_a_crash_that_your_code_catches_is_behaviour_and_its_end_is_a_change(make_repo, caught, kept):
    # page.shown([]) says 'no data' for as long as average([]) raises: with 0.0 it says '0.0'
    result = _check(make_repo({"shop.py": AVERAGE, "page.py": SHOWN % caught}, {"shop.py": GUARDED}))
    assert result.verdict == ("held" if kept else "proven"), result.notes
    assert bool(_fixed(result)) is kept
    if not kept:
        assert dict(result.findings[0].facts)["input"] == "average([])"


@needs_node
@pytest.mark.parametrize("page, kept", [
    ("import { first } from './shop.ts';\nexport function shown(names: string[]): string {\n  try {\n    return first(names);\n"
     "  } catch {\n    return 'nobody';\n  }\n}\n", False),
    ("import { first } from './shop.ts';\nexport function shown(names: string[]): string {\n  try {\n    names.push('Ann');\n"
     "  } catch {\n    return 'nobody';\n  }\n  return first(names);\n}\n", True)])
def test_in_javascript_too_a_crash_that_your_code_catches_is_behaviour(make_repo, page, kept):
    result = _check(make_repo({"shop.ts": FIRST, "page.ts": page}, {"shop.ts": FIRST_GUARDED}))
    assert result.verdict == ("held" if kept else "proven"), result.notes


def test_an_unknown_key_of_your_codes_own_table_is_an_answer_and_no_accident(make_repo):
    # PRICES[code] says that the code has to be one of the table's: with .get(code, 0) an unknown one is free
    old = "PRICES = {'tea': 3, 'coffee': 4}\n\n\ndef price(code: str) -> int:\n    return PRICES[code]\n"
    result = _check(make_repo({"shop.py": old}, {"shop.py": old.replace("PRICES[code]", "PRICES.get(code, 0)")}))
    assert result.verdict == "proven" and not _fixed(result), result.notes
    assert "KeyError" in result.findings[0].expected


def test_what_else_the_change_alters_is_still_proven_beside_the_crash_it_fixes(make_repo):
    new = GUARDED.replace("return sum(xs) / len(xs)", "return round(sum(xs) / len(xs), 1)")
    result = _check(make_repo({"shop.py": AVERAGE}, {"shop.py": new}))
    assert result.verdict == "proven" and [call for call, *_ in _fixed(result)] == ["average([])"]
    assert dict(result.findings[0].facts)["input"] != "average([])"


def test_a_crash_that_ends_in_another_is_neither_a_change_nor_a_fix(make_repo):
    old = "def first(names: list[str]) -> str:\n    return names[0].strip()\n"
    result = _check(make_repo({"shop.py": old}, {"shop.py": old.replace("names[0]", "next(iter(names))")}))
    assert result.verdict == "held" and not result.intended, [f.facts for f in result.findings]
