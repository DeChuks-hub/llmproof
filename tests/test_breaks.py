"""Your tests are proof whatever changed: a test that passes on the old code and fails on the change is a finding
("breaks"), whether or not llmproof could call what changed.

Found on 23 December 2026 by trying 13 changes that break a small project in a blatant way, each with a test of the
project's that shows it: llmproof ran the tests only when it could call a changed function itself, so 12 of the 13 were
HELD, a syntax error and a deleted module among them.
"""

from __future__ import annotations

import sys

from llmproof import report
from llmproof.engine import Options, check


def _check(repo, **options):
    return check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, **options))


def _broken(result) -> list:
    return [(f.call, f.function) for f in result.findings if f.kind == "breaks"]


TOKEN = """import random


def token(n: int) -> str:
    return "".join(random.choice("abc") for _ in range(min(n, 9)))
"""
TOKEN_TEST = "from tokens_ import token\n\n\ndef test_length():\n    assert len(token(5)) == 5\n"


def test_your_tests_run_when_llmproof_can_run_none_of_the_changed_functions(make_repo):
    # Its results are random, so llmproof can compare none of them; your test can tell that they are too short.
    files = {"tokens_.py": TOKEN, "test_tokens.py": TOKEN_TEST}
    result = _check(make_repo(files, {"tokens_.py": TOKEN.replace("min(n, 9)", "min(n, 9) - 1")}))
    assert _broken(result) == [("test_tokens.py::test_length", "tokens_.token")], result.notes
    assert any(n.startswith("skipped tokens_.token: it gives different results") for n in result.notes), result.notes
    # and a change your tests find nothing wrong with is no finding: the summary says what ran, and what didn't
    held = _check(make_repo(files, {"tokens_.py": TOKEN.replace('"abc"', '"abcd"')}, "held"))
    assert held.verdict == "held" and (held.stats.functions, held.stats.tests, held.stats.covering) == (0, 1, 1)
    assert report.summary(held) == ("HELD: llmproof could not run the changed function itself; the notes say why. Your 1 "
                                    "test ran, 1 of them through it, and none shows that the change broke it.")
    assert not any("planted" in n for n in held.notes), held.notes
