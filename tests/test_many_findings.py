"""One run proves so many findings, says which it had no room for, and the next run goes on with those.

Found on 28 December 2026. Of a change that broke 25 functions a check showed 20 proofs, and no word of the other 5: in JavaScript and Go
they were never shown, and in Python only by a second run that nothing asked for. ``--max-findings``, which ``--budget``'s help and the
README named, had never been an option.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from llmproof import cli, engine, goengine, jsengine, report
from llmproof.engine import Options, check

ROOM = "one run proves at most 2 (see --max-findings)"


def python_shop(count: int, more: str = "") -> dict:
    return {"shop.py": "\n\n".join(f"def price{k}(n: int) -> int:\n    return n * {k + 2}{more}\n" for k in range(count))}


def script_shop(count: int, more: str = "") -> dict:
    return {"shop.mjs": "\n".join(f"/** @param {{number}} n */\nexport function price{k}(n) {{\n  return n * {k + 2}{more};\n}}\n" for k in range(count))}


def checked(repo, **options):
    return check(Options(path=str(repo), python=sys.executable, examples=40, jobs=2, mutants=False, max_findings=2, **options))


def named(result) -> list[str]:
    return [f.function.split(".")[-1].split(":")[-1] for f in result.findings]


def left(result) -> list[str]:
    return [note for note in result.notes if "--max-findings" in note]


# ---------------------------------------------------------------- the option

@pytest.mark.parametrize("command", ["check", "review", "watch"])
def test_how_many_findings_one_run_proves_is_an_option(command):
    parser = cli._parser()
    assert parser.parse_args([command]).max_findings == Options().max_findings == 20
    assert parser.parse_args([command, "--max-findings", "3"]).max_findings == 3


def test_the_option_reaches_the_check(tmp_path, make_repo, monkeypatch):
    repo, seen = make_repo({"a.py": "A = 1\n"}, {}), []
    monkeypatch.setattr("llmproof.watch.watch", lambda options: seen.append(options) or 0)
    monkeypatch.setattr(cli, "check", lambda options, say=None: seen.append(options) or engine.Result())
    monkeypatch.setattr(cli, "_emit", lambda result, args: None)
    for command in ("check", "review", "watch"):
        assert cli.main([command, str(repo), "--max-findings", "3"]) == 0
    assert [options.max_findings for options in seen] == [3, 3, 3]


@pytest.mark.parametrize("said", ["0", "-2", "2.5", "all", ""])
def test_a_run_shows_one_finding_at_least(said, capsys):
    # with room for none, a change that breaks something would be HELD
    with pytest.raises(SystemExit) as caught:
        cli._parser().parse_args(["check", f"--max-findings={said}"])
    assert caught.value.code == 2 and "must be a whole number, 1 or more" in capsys.readouterr().err


# ---------------------------------------------------------------- Python

def test_a_run_says_which_findings_it_had_no_room_for_and_the_next_goes_on_with_them(make_repo):
    repo, again = make_repo(python_shop(5), python_shop(5, " + 1")), "; run llmproof again to go on with them"
    runs = [checked(repo) for _ in range(3)]
    assert [named(run) for run in runs] == [["price0", "price1"], [f"price{k}" for k in range(4)], [f"price{k}" for k in range(5)]], report.text(runs[-1])
    assert [left(run) for run in runs] == [[f"left 3 more findings unproven, in shop.price2, shop.price3 and shop.price4: {ROOM}{again}"],
                                           [f"left 1 more finding unproven, in shop.price4: {ROOM}{again}"], []]


def test_it_asks_for_another_run_only_where_that_goes_further(make_repo):
    # both are of one function, which the next run would check from the start, with room for as many
    old = "def tidy(text: str) -> str:\n    return text.strip()\n"
    repo = make_repo({"shop.py": old}, {"shop.py": old.replace("text.strip()", '">" + text.strip()')})
    result = check(Options(path=str(repo), python=sys.executable, jobs=2, mutants=False, max_findings=1))
    assert [f.kind for f in result.findings] == ["changed"]
    assert left(result) == ["left 1 more finding unproven, in shop.tidy: one run proves at most 1 (see --max-findings)"]
    other = make_repo(python_shop(3), python_shop(3, " + 1"), name="other")
    assert left(checked(other, session=False)) == [f"left 1 more finding unproven, in shop.price2: {ROOM}"]


def test_callers_that_break_for_the_same_reason_are_not_left_over(make_repo):
    # the one that is shown names the lines of the others
    rate = "def rate(kind: str) -> float:\n    return 0.5 if kind == 'full' else 0.25\n"
    shop = "from rates import rate\n\n\n" + "\n\n".join(f"def price{k}(n: int) -> float:\n    return n * rate('full') + {k}\n" for k in range(4))
    repo = make_repo({"rates.py": rate, "shop.py": shop}, {"rates.py": rate.replace("kind: str", "kind: str, year: int")})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, jobs=2, mutants=False, max_findings=1))
    assert [(f.kind, f.function) for f in result.findings] == [("caller", "shop.price0")] and left(result) == [], report.text(result)
    assert dict(tuple(fact) for fact in result.findings[0].facts)["used too"] == "shop.py:9, shop.py:13, shop.py:17"


def test_a_finding_that_cannot_be_proven_takes_no_other_ones_place(make_repo, monkeypatch):
    # with room for two, two whose tests prove nothing hid three that do: HELD
    real = engine._Run._verify
    monkeypatch.setattr(engine._Run, "_verify", lambda run, written: {
        rel: said for rel, said in real(run, written).items() if "price0" not in rel and "price1" not in rel})
    result = checked(make_repo(python_shop(5), python_shop(5, " + 1")))
    assert named(result) == ["price2", "price3"] and result.verdict == "proven", report.text(result)
    assert left(result)[0].startswith(f"left 1 more finding unproven, in shop.price4: {ROOM}") and result.stats.dropped == 2


# ---------------------------------------------------------------- JavaScript

def test_a_javascript_run_says_which_findings_it_had_no_room_for(make_repo):
    result = checked(make_repo(script_shop(5), script_shop(5, " + 1")))
    assert named(result) == ["price0", "price1"], report.text(result)
    assert left(result) == [f"left 3 more JavaScript findings unproven, in shop.mjs:price2, shop.mjs:price3 and shop.mjs:price4: {ROOM}"]


def test_a_javascript_finding_that_cannot_be_proven_takes_no_other_ones_place(make_repo, monkeypatch):
    real = jsengine._JsRun._run_test
    monkeypatch.setattr(jsengine._JsRun, "_run_test", lambda run, rel, t, old=False: (
        ("missing", "") if t.label.endswith(("price0", "price1")) else real(run, rel, t, old=old)))
    result = checked(make_repo(script_shop(5), script_shop(5, " + 1")))
    assert named(result) == ["price2", "price3"] and result.stats.dropped == 2, report.text(result)
    assert {f.call for f in result.findings} == {"price2(1)", "price3(1)"}  # made as simple as those that came first
    assert left(result) == [f"left 1 more JavaScript finding unproven, in shop.mjs:price4: {ROOM}"]


# ---------------------------------------------------------------- Go (what its tests say is made up here: test_go.py runs them)

@pytest.mark.parametrize("lost, shown, rest", [
    ((), ["Price0", "Price1"], "left 3 more Go findings unproven, in shop.go:Price2, shop.go:Price3 and shop.go:Price4"),
    (("Price0", "Price1"), ["Price2", "Price3"], "left 1 more Go finding unproven, in shop.go:Price4"),
])
def test_a_go_run_says_which_findings_it_had_no_room_for(tmp_path, monkeypatch, lost, shown, rest):
    result = engine.Result()
    run = goengine._GoRun(tmp_path, SimpleNamespace(sha="0123456789"), [], None, Options(max_findings=2), None, lambda text: None, result, "go")
    run.base_dir = tmp_path / "old"
    monkeypatch.setattr(run, "_source", lambda c, test, command: "package shop\n")
    monkeypatch.setattr(run, "_run_test", lambda tree, t, path, test: (
        "missing" if t.name in lost else "passed" if tree == run.base_dir else "failed", ""))
    ended, now = {"k": "ok", "r": "6"}, {"k": "ok", "r": "7"}
    run.finish([goengine._Candidate("changed", goengine.Target("shop.go", f"Price{k}", "shop", "", [], ["int"], 3, 5), ["3"], ended, now,
                                    {"differs": 1, "compared": 1}) for k in range(5)])
    assert named(result) == shown and result.stats.dropped == len(lost)
    assert result.notes == [f"{rest}: {ROOM}"]
