"""The score (`llmproof stats`), `llmproof keep`, and `llmproof watch`."""

from __future__ import annotations

import io
import json
import sys

from llmproof import history
from llmproof.engine import Finding, Options, Result
from llmproof.keep import keep, keepable
from llmproof.watch import watch


def _result(*calls) -> Result:
    findings = [Finding("weak-tests", "shop.price", "shop.py", 3, "Your tests miss a bug", call, []) for call in calls]
    return Result(base="HEAD (abc1234)", changed=["shop.price"], findings=findings)


def test_the_score_counts_catches_and_the_ones_that_got_fixed(tmp_path):
    history.record(tmp_path, ".llmproof", _result("price(1)", "price(2)"), now=1000)
    history.record(tmp_path, ".llmproof", _result("price(2)"), now=2000)  # price(1) was fixed
    history.record(tmp_path, ".llmproof", _result(), now=3000)  # and so was price(2)
    text = history.summary(tmp_path, now=4000)
    assert text.startswith("llmproof caught 2 bugs in the last 7 days; 2 of them are fixed.")
    assert "3 checks, 1 of them HELD" in text
    history.record(tmp_path, ".llmproof", _result("price(1)"), now=5000)  # it came back
    assert "2 bugs in the last 7 days; 1 of them is fixed" in history.summary(tmp_path, now=6000)
    assert history.summary(tmp_path, days=1, now=10**9).startswith("llmproof has no checks")


def test_keep_copies_only_the_tests_that_pass_on_your_code(tmp_path):
    findings = tmp_path / ".llmproof" / "findings"
    findings.mkdir(parents=True)
    for name in ("test_price_catches_bug.py", "test_price_catches_bug_2.py", "test_total_new_behaviour.py",
                 "test_price_changed.py", "test_mean_crash.py"):
        (findings / name).write_text("def test_x():\n    pass\n", encoding="utf-8")
    (findings / "conftest.py").write_text(
        '"""Written by llmproof."""\nROOT = Path(os.environ.get("LLMPROOF_PROJECT_ROOT") or '
        "Path(__file__).resolve().parent / '../..')\n", encoding="utf-8")
    assert [p.name for p in keepable(findings)] == ["test_price_catches_bug.py", "test_price_catches_bug_2.py",
                                                     "test_total_new_behaviour.py"]
    written = keep(tmp_path)
    kept = tmp_path / "tests" / "llmproof"
    assert sorted(p.name for p in written) == ["conftest.py", "test_price_catches_bug.py",
                                               "test_price_catches_bug_2.py", "test_total_new_behaviour.py"]
    assert "'../..'" in (kept / "conftest.py").read_text(encoding="utf-8")  # tests/llmproof is two levels down
    assert not (kept / "test_price_changed.py").exists()  # a failing test shows a bug; it is not kept


def test_watch_checks_once_and_reports_one_line(make_repo):
    repo = make_repo({"fees.py": "def fee(amount: int) -> int:\n    return amount // 10\n"},
                     {"fees.py": "def fee(amount: int) -> int:\n    return amount // 10 + 1\n"})
    out = io.StringIO()
    watch(Options(path=str(repo), python=sys.executable, mutants=False, examples=30), interval=0.1, runs=1, out=out)
    text = out.getvalue()
    assert "PROVEN: 1 proof" in text and "Behaviour changed: fees.fee" in text
    lines = (repo / ".llmproof" / "history.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[-1])["verdict"] == "proven"


def test_the_badge_says_proof_checked_and_can_carry_the_score(tmp_path):
    plain = history.badge()
    assert plain.startswith("[![proof-checked: llmproof](https://img.shields.io/badge/proof--checked-llmproof-2ea44f)")
    history.record(tmp_path, ".llmproof", _result("price(1)", "price(2)"), now=history.time.time() - 60)
    history.record(tmp_path, ".llmproof", _result("price(2)"), now=history.time.time())
    assert "proof--checked-2%20caught%2C%201%20fixed-2ea44f" in history.badge(tmp_path)
