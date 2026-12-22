"""Starts pytest as ``python -m pytest`` does, with llmproof's swaps in place first.

llmproof runs your tests with ``python -m llmproof_pytest``, a copy of this file in its own folder (bin/), and loads
its plugin with ``-p llmproof_plugin``. pytest puts the options your settings add (addopts) before the ones llmproof
gives it, so a plugin they name (``-p``) loads before llmproof's own, and may import your code: a module imported then
is never swapped for its old version or a planted bug (LLMPROOF_MUTANT), and your tests run your code in its place. A
test the change broke seemed to fail on the old code too, and a planted bug seemed to get past your tests. Found on
SWE-bench: scikit-learn's setup.cfg loads sklearn.tests.random_seed, which imports sklearn. Here each swap is in place
before pytest starts, and llmproof's plugin puts it ahead of the import hook pytest adds (install_override).
"""

from __future__ import annotations

import json
import os
import sys


def main() -> int:
    mutant = os.environ.get("LLMPROOF_MUTANT")
    if mutant:
        from llmproof_harness import install_override

        with open(mutant, encoding="utf-8") as fh:
            swaps = json.load(fh)
        for swap in swaps if isinstance(swaps, list) else [swaps]:
            install_override(swap["module"], swap["file"], swap["replacement"])
    try:
        import pytest
    except ModuleNotFoundError as exc:
        if exc.name != "pytest":  # pytest is there, and something it needs isn't: its traceback says what
            raise
        print(f"{sys.executable}: No module named pytest", file=sys.stderr)  # as python -m pytest says it, which
        return 1  # llmproof reads: then it says pytest isn't installed, and how to install it

    sys.argv[0] = os.path.join(os.path.dirname(pytest.__file__), "__main__.py")  # as python -m pytest has it
    start = getattr(pytest, "console_main", None) or pytest.main  # console_main: pytest 6.2 and later
    return start()


if __name__ == "__main__":
    raise SystemExit(main())
