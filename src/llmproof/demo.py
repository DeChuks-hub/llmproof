"""``llmproof demo``: a small shop project, an AI-style change with three bugs, and weak AI-style tests.

The change "adds support for percentage discounts". It also moves the bulk-order
boundary, breaks a promise the old code kept, and adds a helper that crashes on
an empty list. The tests still pass, which is the point: llmproof finds all of
it, and every finding is a test you can run. No API key and no network.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
from pathlib import Path

from .engine import Options, Result, check

PRICING_BEFORE = '''"""Prices for a small online shop."""


def apply_discount(price: float, rate: float) -> float:
    """Price after a discount. rate is a fraction: 0.2 means 20% off."""
    if not 0 <= rate <= 1:
        raise ValueError("rate must be between 0 and 1")
    return round(price * (1 - rate), 2)


def bulk_price(unit_price: float, quantity: int) -> float:
    """Orders of 10 or more get 10% off."""
    total = unit_price * quantity
    if quantity >= 10:
        total = apply_discount(total, 0.1)
    return round(total, 2)
'''

PRICING_AFTER = '''"""Prices for a small online shop."""


def apply_discount(price: float, rate: float) -> float:
    """Price after a discount. rate can be a fraction (0.2) or a percentage (20)."""
    if rate > 1:
        rate = rate / 100
    if rate < 0:
        raise ValueError("rate must not be negative")
    return round(price * (1 - rate), 2)


def bulk_price(unit_price: float, quantity: int) -> float:
    """Orders of 10 or more get 10% off."""
    total = unit_price * quantity
    if quantity > 10:
        total = apply_discount(total, 0.1)
    return round(total, 2)


def average_order(totals: list[float]) -> float:
    """The average value of a list of order totals."""
    return round(sum(totals) / len(totals), 2)
'''

TESTS = '''from shop.pricing import apply_discount, average_order, bulk_price


def test_apply_discount():
    assert apply_discount(100.0, 0.2) == 80.0


def test_bulk_price():
    assert bulk_price(2.0, 20) == 36.0
    assert bulk_price(2.0, 1) == 2.0


def test_average_order():
    assert average_order([10.0, 20.0]) == 15.0
'''

OLD_TESTS = TESTS.replace(", average_order", "").split("\n\ndef test_average_order")[0] + "\n"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=llmproof demo", "-c", "user.email=demo@example.invalid",
                    "-c", "commit.gpgsign=false", *args], cwd=str(repo), check=True, capture_output=True)


def make_project(folder: Path) -> Path:
    """Create the demo repository: one commit, then the AI-style change left uncommitted."""
    repo = folder / "shop-demo"
    (repo / "shop").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "shop" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "conftest.py").write_text("# Lets pytest import the shop package from the project folder.\n",
                                      encoding="utf-8")
    (repo / "shop" / "pricing.py").write_text(PRICING_BEFORE, encoding="utf-8")
    (repo / "tests" / "test_pricing.py").write_text(OLD_TESTS, encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "Prices for the shop")
    (repo / "shop" / "pricing.py").write_text(PRICING_AFTER, encoding="utf-8")
    (repo / "tests" / "test_pricing.py").write_text(TESTS, encoding="utf-8")
    return repo


def run(say) -> Result | None:
    if importlib.util.find_spec("pytest") is None:
        sys.stderr.write("llmproof demo needs pytest in this Python: python -m pip install pytest\n")
        return None
    repo = make_project(Path(tempfile.mkdtemp(prefix="llmproof-demo-")))
    say(f"made a demo project with an AI-style change in {repo}")
    result = check(Options(path=str(repo), python=sys.executable), say=say)
    result.notes.append(f"the demo project and its findings are in {repo}")
    return result
