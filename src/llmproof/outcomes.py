"""Comparing what code did on the same input, and saying it in plain words."""

from __future__ import annotations

import math
from pathlib import Path

# Errors that code raises by accident, not on purpose. A crash with one of these on an
# input that matches every type hint is a bug report the developer cannot argue with.
ACCIDENTAL_ERRORS = {("builtins", n) for n in ("IndexError", "KeyError", "ZeroDivisionError", "AttributeError",
                                                  "TypeError", "UnboundLocalError", "NameError", "AssertionError",
                                                  "StopIteration")} | {("decimal", "DivisionByZero")}


def _close(x: float, y: float) -> bool:
    if math.isnan(x) and math.isnan(y):  # nan is close to nothing, itself included; both nan is one result
        return True
    return math.isclose(x, y, rel_tol=1e-9, abs_tol=1e-12)  # an infinity is close only to itself


def same_value(a: dict, b: dict) -> bool:
    """Equality of two recorded values, as Python's ``==`` would see them (floats with a tiny tolerance)."""
    (ka, va), = a.items()
    (kb, vb), = b.items()
    if ka != kb:
        if {ka, kb} == {"v", "f"}:  # 2 == 2.0
            number = va if ka == "v" else vb
            other = float(vb if ka == "v" else va)
            return isinstance(number, int) and _close(float(number), other)
        return False
    if ka == "f":
        return _close(float(va), float(vb))
    if ka in ("l", "t", "s", "fs", "it"):
        return len(va) == len(vb) and all(same_value(x, y) for x, y in zip(va, vb))
    if ka == "d":
        return len(va) == len(vb) and all(same_value(k1, k2) and same_value(v1, v2)
                                          for (k1, v1), (k2, v2) in zip(va, vb))
    if ka in ("dc", "new"):  # [module, class, {field: value}]
        return va[:2] == vb[:2] and set(va[2]) == set(vb[2]) and all(same_value(va[2][k], vb[2][k]) for k in va[2])
    if ka == "o":  # [module, class, attributes as a recorded dict, or None when only the type is known]
        if va[:2] != vb[:2]:
            return False
        if va[2] is None or vb[2] is None:
            return va[2] is None and vb[2] is None
        return same_value(va[2], vb[2])
    if ka == "nt":
        return va[:2] == vb[:2] and len(va[2]) == len(vb[2]) and all(same_value(x, y) for x, y in zip(va[2], vb[2]))
    if ka == "trunc":
        return True
    if ka in ("nd", "ng"):  # [dtype, (shape,) values]: floats in an array as floats anywhere
        return va[:-1] == vb[:-1] and same_value(va[-1], vb[-1])
    if ka == "calls":  # a Mock's [count, [[args, kwargs], ...]]
        return va[0] == vb[0] and len(va[1]) == len(vb[1]) and all(
            same_value(x[0], y[0]) and same_value(x[1], y[1]) for x, y in zip(va[1], vb[1]))
    return va == vb


def _same_mutations(a, b) -> bool:
    a, b = a or {}, b or {}
    return set(a) == set(b) and all(same_value(a[k], b[k]) for k in a)


def same_outcome(a: dict | None, b: dict | None, declared: bool = True) -> bool | None:
    """Whether two outcomes show the same behaviour; None when they cannot be compared.

    ``a`` is the reference (the old code, or your current code when checking a
    mutant). On inputs whose types were guessed rather than declared, the
    reference raising an error means the input was probably invalid, so the
    pair is not compared. Nor is one where a version went without something this
    machine lacks that the other never asked for (missing).
    """
    if a is None or b is None or a["k"] in ("skip", "timeout") or b["k"] in ("skip", "timeout") or missing(a, b):
        return None
    if not declared and a["k"] == "raise":
        return None
    if a["k"] != b["k"]:
        return False
    if a["k"] == "raise":  # the same error, and the callbacks it was handed called alike before it (its retries)
        return a["x"] == b["x"] and _same_mutations(a.get("m"), b.get("m"))
    return same_value(a["r"], b["r"]) and _same_mutations(a.get("m"), b.get("m"))


def missing(a: dict, b: dict) -> list:
    """What one of two calls did what it did for want of, and the other never asked for, as [kind, name] pairs: a program,
    a file, an environment variable (_harness.Lacks). Where the code runs for real it is there, so the two can't be
    compared. Where both asked for it, each went without, and what differs is what the code does then."""
    return [lack for one, other in ((a, b), (b, a)) for lack in one.get("lacks") or () if lack not in (other.get("asked") or ())]


def is_crash(outcome: dict | None, root: Path) -> bool:
    """An accidental error (not a deliberate ``raise``) thrown from the project's own code, and not for want of something
    this machine lacks."""
    if not outcome or outcome["k"] != "raise" or outcome.get("deliberate") or outcome.get("lacks"):
        return False
    if tuple(outcome["x"]) not in ACCIDENTAL_ERRORS or not outcome.get("at"):
        return False
    return in_project(outcome["at"][0], root)


# What a changed function's new version may raise by accident where its old version returned. ValueError counts here
# (int('-10.0') in astropy-14508's wrong patch): the old version took the same input, so the input was fine.
REGRESSION_ERRORS = ACCIDENTAL_ERRORS | {("builtins", n) for n in ("ValueError", "OverflowError", "RecursionError")}


def crashes_where_it_returned(before: dict | None, now: dict | None, root: Path) -> bool:
    """The new version raises by accident, in the project's own code (not from a raise statement), where the old
    version returned: a crash no task asks for, even one that asks to change the function."""
    if not before or before["k"] != "ok" or not now or now["k"] != "raise" or now.get("deliberate"):
        return False
    if tuple(now["x"]) not in REGRESSION_ERRORS or not now.get("at"):
        return False
    return in_project(now["at"][0], root)


def in_project(filename: str, root: Path) -> bool:
    if "<frozen " in filename:  # Python's own: a relative path, which any folder would hold
        return False
    try:
        path = Path(filename).resolve()
        rel = path.relative_to(root.resolve())
    except (ValueError, OSError):
        return False
    return not any(part in (".venv", "venv", "env", "site-packages", "node_modules") for part in rel.parts)


def exception_name(outcome: dict) -> str:
    module, name = outcome["x"]
    return name if module == "builtins" else f"{module}.{name}"


def describe(outcome: dict | None, value_text) -> str:
    """'returned 22.5', 'raised ValueError: rate must be positive', 'did not finish within the time limit'."""
    if outcome is None:
        return "was not run"
    kind = outcome["k"]
    if kind == "ok":
        return f"returned {value_text(outcome['r'])}"
    if kind == "raise":
        msg = outcome.get("msg") or ""
        return f"raised {exception_name(outcome)}" + (f": {_short(msg)}" if msg else "")
    if kind == "timeout":
        return "did not finish within the time limit"
    return outcome.get("why", "could not be run")


def present(described: str) -> str:
    """'returned 25.0' -> 'returns 25.0', for sentences about the code as it is now."""
    for past, now in (("returned ", "returns "), ("raised ", "raises ")):
        if described.startswith(past):
            return now + described[len(past):]
    return described


def _short(text: str, limit: int = 90) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."
