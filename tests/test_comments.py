"""Rendering a saved result as a pull-request comment, in a job that must not trust the result."""

from __future__ import annotations

import json
import re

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
    result.intended = [{"function": "shop.pricing.apply_discount", "call": "apply_discount(2.5, 2.5)",
                        "before": "raised ValueError", "now": "returned 2.44", "matched": "apply_discount",
                        "via": "shop.cart.checkout"},
                       {"function": "shop.pricing.average", "call": "average([])", "before": "raised ZeroDivisionError: division by zero",
                        "now": "returned 0.0", "fixed": 1, "compared": 200}]
    result.task_checks = {
        "agent": "claude", "state": "ran", "why": "", "written": 4, "confirmed": ["test_total_adds_tax"],
        "failing": [{"test": "test_empty_cart_totals_zero", "failure": "assert None == 0", "old": "passed",
                     "file": ".llmproof/task-checks/test_task_empty_cart_totals_zero.py",
                     "command": "python -m pytest .llmproof/task-checks/test_task_empty_cart_totals_zero.py"}],
        "unfit": [{"test": "test_discount", "why": "TypeError: total() got an unexpected keyword argument"}],
        "blocked": [{"test": "test_receipt", "why": "writing a file"}], "left_out": 0, "counted": False,
        "folder": ".llmproof/task-checks", "cached": False}
    result.stats.inputs, result.stats.seconds = 200, 3.2
    result.stats.phases = {"inputs": 1.1, "planted bugs": 1.9, "other": 0.2}
    return result


def test_a_saved_result_renders_exactly_like_the_live_one():
    original = _result()
    again = report.from_json(json.loads(json.dumps(report.to_json(original))))
    assert report.markdown(again) == report.markdown(original)
    assert report.comment(again).startswith(report.COMMENT_MARKER + "\n### llmproof: PROVEN")
    fixed = "- `shop.pricing.average`: `average([])` `raised ZeroDivisionError: division by zero` before, now `returns 0.0` (on 1 of 200 inputs tried)"
    assert fixed in report.markdown(again).partition("Crashes this change fixes")[2]


def test_a_saved_result_keeps_its_stats_and_the_other_test_files_it_ran_as_texts():
    # The SWE-bench summary places each developer test a wrong patch fails among the other test files llmproof ran,
    # read back from the report. The loader read every stat as a number: a list or a dict came back as 0.
    original = _result()
    original.stats.related, original.stats.related_files = 2, ["tests/test_a.py", "tests/test_b.py"]
    original.stats.related_unrun, original.stats.unwritten = ["tests/test_c.py"], {"Node": 3, "Quantity": 1}
    original.stats.left_out = {"tests/test_d.py::test_x": "fails on the old code too"}  # and why, which it shows too
    original.stats.unrunnable = ["src/App.tsx", "src/Card.vue"]  # changed files llmproof can't run yet
    again = report.from_json(json.loads(json.dumps(report.to_json(original))))
    assert again.stats == original.stats
    data = report.to_json(original)
    data["stats"].update(related_files="tests/test_a.py", related_unrun=[{"x": 1}, "t" * 1000, *["u.py"] * 300],
                         unwritten={"Node": "3", **{f"T{n}": n for n in range(50)}},
                         left_out={"t" * 1000: "w" * 1000, "tests/test_e.py::test_y": 3, **{f"t{n}": "" for n in range(200)}})
    back = report.from_json(data).stats
    assert back.related_files == [] and back.related_unrun[0] == "t" * 300 and len(back.related_unrun) == 99
    assert back.unwritten["Node"] == 0 and len(back.unwritten) == 12
    assert back.left_out["t" * 300] == "w" * 200 and "tests/test_e.py::test_y" not in back.left_out
    assert len(back.left_out) == 99
    data["stats"]["left_out"] = ["tests/test_d.py::test_x"]
    assert report.from_json(data).stats.left_out == {}
    data.update(changed=[])  # a report that names a file llmproof can't run, though no such file: read, then summed up
    data["stats"]["unrunnable"] = ["notes.txt", 3]
    odd = report.from_json(data)
    assert odd.stats.unrunnable == ["notes.txt"]
    assert report.summary(odd).startswith("HELD: nothing llmproof can check yet changed since")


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


def test_a_finding_whose_proof_is_one_of_your_tests_shows_no_test_of_llmproofs(tmp_path):
    # "Your change breaks one of your tests": the proof is your own test, run by its id, so the comment folds no
    # test file underneath, and code scanning has a rule for it.
    broken = Finding("breaks", "calc.double", "calc.py", 1, "Your change breaks one of your tests",
                     "test_calc.py::test_double", [("your test", "test_calc.py::test_double"),
                                                   ("on the old code", "it passes (3380df7)"),
                                                   ("on your code", "assert 7 == 6")],
                     "passes, as on 3380df7", "assert 7 == 6", None, "test_calc.py", "test_double", "",
                     "python -m pytest test_calc.py::test_double",
                     "fails on your code (2 fresh runs), passes on 3380df7 (2 fresh runs)")
    result = Result(base="HEAD (3380df7)", changed=["calc.double"], findings=[broken])
    comment = report.markdown(result)
    assert "Your change breaks one of your tests" in comment and "<details><summary>The test" not in comment
    assert "Run it: `python -m pytest test_calc.py::test_double`" in comment
    assert "If a change that breaks one of your tests is what you wanted, update that test." in report.text(result)
    [found] = report.sarif(result)["runs"][0]["results"]
    assert found["ruleId"] == "breaks" and found["level"] == "error" and "breaks" in report.SARIF_RULES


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


# T7: everything built from the project's text (and, in the comment job, from a report a stranger's pull request
# may have written) is escaped: no Markdown, HTML, @mention, terminal escape code or workflow command gets through.

PAYLOAD = "x <img src=https://evil.example/p.png> @everyone [click](https://evil.example) ![i](https://evil.example/i)"
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")


HTML_CODE = re.compile(r"<code>[^<]*</code>")
TEMPLATE_TAGS = ("<!-- llmproof -->", "<details>", "</details>", "<summary>", "</summary>")


def _rendered_as_markdown(text: str) -> str:
    """What GitHub renders: the comment without its code spans, fenced blocks and <code> elements. A line that
    opens an HTML block (<details>...) is HTML up to the next blank line, where backticks make no code span."""
    out, fence, html = [], None, False
    for line in text.splitlines():
        stripped = line.strip()
        if fence:
            if stripped and set(stripped) == {"`"} and len(stripped) >= len(fence):
                fence = None
            continue
        if not stripped:
            html = False
        elif not html and re.match(r"<(details|summary)[\s>/]", stripped, re.I):
            html = True
        if html:
            line = HTML_CODE.sub("", line)
        else:
            opening = re.match(r"`{3,}", stripped)
            if opening:
                fence = opening.group(0)
                continue
            line = CODE_SPAN.sub("", line)
        for tag in TEMPLATE_TAGS:
            line = line.replace(tag, "")
        out.append(line)
    return "\n".join(out)


def _poisoned(value):
    if isinstance(value, str):
        return PAYLOAD
    if isinstance(value, dict):
        return {k: _poisoned(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_poisoned(v) for v in value]
    return value


def test_no_field_of_a_hostile_report_reaches_the_comment_outside_a_code_span():
    data = _poisoned(report.to_json(_result()))
    data["tool"] = "llmproof"
    data["task_checks"]["state"] = "ran"  # so every line of the task checks renders, each value poisoned
    for stopped, changed in ((None, ["shop.f"]), (None, []), (PAYLOAD, ["shop.f"])):
        # entries of the wrong shape are left out, and the rest still rendered: changes the intent asked for too
        variant = dict(data, stopped=stopped, changed=changed, findings=[42, *data["findings"]],
                       intended=["not an object", *data["intended"], {**data["intended"][1], "fixed": PAYLOAD},
                                 {**data["intended"][1], "compared": PAYLOAD}])
        back = report.from_json(variant)
        assert (len(back.findings), len(back.intended)) == (1, 4)
        comment = report.comment(back)
        assert ("Asked for, so not counted" in comment) is (stopped is None)  # a stopped check shows only why
        assert ("Crashes this change fixes" in comment) is (stopped is None)
        assert ("blocked: " in comment and "fails on your change: " in comment) is (stopped is None)
        markdown = _rendered_as_markdown(comment)
        assert "evil.example" not in markdown and "@everyone" not in markdown, markdown


def test_a_comment_cut_to_githubs_limit_never_ends_inside_a_code_span():
    # A report too long for one comment is cut. Cut inside a code span, the span never closes, and what
    # followed its opening backtick, a hostile value included, is read as Markdown.
    for filler in range(0, 2000, 97):
        data = report.to_json(_result())
        data["findings"][0]["facts"] = [{"label": "input", "text": "y" * filler + PAYLOAD + "y" * 1500}] * 12
        data["findings"] *= 20
        markdown = _rendered_as_markdown(report.comment(report.from_json(data)))
        assert "evil.example" not in markdown, (filler, markdown[-400:])


CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def test_the_terminal_never_receives_control_characters_or_workflow_commands_from_the_project(capsys):
    hostile = "a\x1b]52;c;ZXZpbA==\x07b\x1b[2J\rc\x9b31m\n::error title=x::injected\n  ::set-output name=a::b"
    result = _result()
    finding = result.findings[0]
    finding.facts = [("input", hostile), ("before", hostile)]
    finding.actual = finding.expected = finding.checked = hostile
    finding.suspect = {"file": "a.py", "line": 1, "code": hostile}
    result.notes = [hostile]
    result.intended = [{"function": "f", "call": hostile, "before": hostile, "now": "returned " + hostile,
                        "matched": "x"}]
    for text in (report.text(result), report.text(Result(stopped=hostile))):
        assert not CONTROL.search(text), repr(text)
        assert not [line for line in text.splitlines() if line.lstrip().startswith("::")], text
    cli._progress(False)(hostile)
    err = capsys.readouterr().err
    assert not CONTROL.search(err) and not [line for line in err.splitlines() if line.lstrip().startswith("::")]


def test_in_github_actions_the_report_runs_no_workflow_command(tmp_path, monkeypatch, capsys):
    path = tmp_path / "report.json"
    data = report.to_json(_result())
    data["findings"][0]["test"]["source"] = "x = 1\n::error title=injected::from a stranger\n"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert cli.main(["render", str(path)]) == 0
    lines = capsys.readouterr().out.splitlines()
    first, last = lines[0], lines[-1]
    assert first.startswith("::stop-commands::") and len(first.split("::")[2]) >= 32
    assert last == f"::{first.split('::')[2]}::"  # workflow commands resume only after llmproof's own output
    monkeypatch.delenv("GITHUB_ACTIONS")
    assert cli.main(["render", str(path)]) == 0
    assert not capsys.readouterr().out.startswith("::stop-commands::")
