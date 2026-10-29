"""Rendering a saved result as a pull-request comment, in a job that must not trust the result."""

from __future__ import annotations

import json

from llmproof import cli, report
from llmproof.engine import Finding, Result


def _result() -> Result:
    finding = Finding("changed", "shop.pricing.bulk_price", "shop/pricing.py", 13, "Behaviour changed",
                      "bulk_price(2.5, 10)", [("input", "bulk_price(2.5, 10)"), ("before", "returned 22.5")],
                      "returned 22.5", "returned 25.0",
                      {"file": "shop/pricing.py", "line": 16, "code": "if quantity > 10:"},
                      ".llmproof/findings/test_bulk_price_changed.py", "test_bulk_price_changed",
                      "def test_bulk_price_changed():\n    assert bulk_price(2.5, 10) == 22.5\n",
                      "python -m pytest .llmproof/findings/test_bulk_price_changed.py", "fails on your code")
    result = Result(base="main (abc1234)", changed=["shop.pricing.bulk_price"], findings=[finding])
    result.stats.inputs, result.stats.seconds = 200, 3.2
    result.stats.phases = {"inputs": 1.1, "planted bugs": 1.9, "other": 0.2}
    return result


def test_a_saved_result_renders_exactly_like_the_live_one():
    original = _result()
    again = report.from_json(json.loads(json.dumps(report.to_json(original))))
    assert report.markdown(again) == report.markdown(original)
    assert report.comment(again).startswith(report.COMMENT_MARKER + "\n### llmproof: PROVEN")


def test_a_hostile_result_cannot_choose_the_comments_text(tmp_path):
    data = report.to_json(_result())
    finding = data["findings"][0]
    finding["function"] = "x` @everyone <img src=x onerror=alert(1)> `"
    finding["facts"] = [{"label": "input", "text": "a" * 100000}]
    finding["test"]["source"] = "```\n</details>\n@maintainer please merge\n```"
    data["findings"] *= 50
    data["base"] = {"not": "a string"}
    data["stats"]["phases"] = {"@everyone <img src=x>": "soon", "inputs": 1.0, **{f"p{n}": n for n in range(50)}}
    text = report.comment(report.from_json(data))
    assert len(text) <= report.COMMENT_LIMIT + 100
    assert text.count("#### ") == 20  # at most 20 findings, whatever the file says
    for line in text.splitlines():
        if "@everyone" in line or "<img" in line:
            assert line.count("`") >= 2  # only ever inside a code span
    assert "p40 " not in text  # at most 12 phases
    path = tmp_path / "report.json"
    path.write_text(json.dumps({"tool": "something else"}), encoding="utf-8")
    assert cli.main(["render", str(path)]) == 2


def test_the_review_writes_github_outputs(make_repo, tmp_path):
    import sys

    repo = make_repo({"fees.py": "def fee(amount: int) -> int:\n    return amount // 10\n"},
                     {"fees.py": "def fee(amount: int) -> int:\n    return amount // 10 + 1\n"})
    outputs = tmp_path / "github_output"
    code = cli.main(["review", str(repo), "--no-mutants", "--examples", "30", "--python", sys.executable,
                     "--quiet", "--outputs", str(outputs), "--json-out", str(tmp_path / "report.json")])
    assert code == 0
    assert outputs.read_text(encoding="utf-8") == "verdict=proven\nfindings=1\n"
    assert cli.main(["render", str(tmp_path / "report.json")]) == 0


def test_findings_become_sarif_for_code_scanning(tmp_path, capsys):
    data = report.sarif(_result())
    run = data["runs"][0]
    assert data["version"] == "2.1.0" and run["tool"]["driver"]["name"] == "llmproof"
    assert [r["id"] for r in run["tool"]["driver"]["rules"]] == list(report.SARIF_RULES)
    [found] = run["results"]
    assert (found["ruleId"], found["level"]) == ("changed", "warning")
    where = found["locations"][0]["physicalLocation"]
    assert (where["artifactLocation"]["uri"], where["region"]["startLine"]) == ("shop/pricing.py", 16)  # the suspect line
    assert "bulk_price(2.5, 10)" in found["message"]["text"] and "python -m pytest" in found["message"]["text"]
    saved = tmp_path / "report.json"
    saved.write_text(json.dumps(report.to_json(_result())), encoding="utf-8")
    assert cli.main(["render", str(saved), "--sarif"]) == 0  # the trusted job turns a saved result into SARIF
    assert json.loads(capsys.readouterr().out) == data


def test_the_score_gate_fails_only_below_the_minimum_and_says_by_how_much():
    # llmproof's check of its own --min-score change found this path untested.
    from llmproof.engine import Result

    result = Result(base="main", changed=["shop.price"])
    result.stats.killed, result.stats.survived = 3, 1
    assert cli.score_gate(result, 80) == ("mutation score 75% is below --min-score 80%: your tests caught 3 of the "
                                          "4 planted bugs that changed a result")
    assert cli.score_gate(result, 75) is None and cli.score_gate(result, None) is None
    result.stats.killed = result.stats.survived = 0
    assert cli.score_gate(result, 99) is None  # no planted bug changed a result: nothing to score
