"""C8: what the README says llmproof does is what it does: its commands, flags and exit codes."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import pytest

from llmproof import cli
from llmproof.errors import EXIT_INTERRUPTED, EXIT_OK, EXIT_PROOF, EXIT_STOPPED

README = Path(__file__).resolve().parents[1] / "README.md"
pytestmark = pytest.mark.skipif(not README.exists(), reason="the source archive has no README to check")


def _code(text: str) -> list[str]:
    """The README's code: fenced blocks, and inline spans outside them."""
    blocks = re.findall(r"```[a-z]*\n(.*?)```", text, re.S)
    spans = re.findall(r"`([^`\n]+)`", re.sub(r"```.*?```", "", text, flags=re.S))
    return blocks + spans


def test_every_command_and_flag_the_readme_names_exists():
    parser = cli._parser()
    commands = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices
    missing, seen = [], set()
    for code in _code(README.read_text(encoding="utf-8")):
        for line in code.splitlines():
            line = line.split(" # ", 1)[0]
            # a command starts a line (or a span, or a quoted command in a settings file); output that
            # mentions llmproof, such as "each a test llmproof ran", doesn't
            for match in re.finditer(r"(?:^|[\"'$>]\s*)llmproof\s+([a-z][a-z-]*)([^|&;\"]*)", line.strip()):
                command, rest = match.groups()
                seen.add(command)
                if command not in commands:
                    missing.append(f"llmproof {command}")
                    continue
                known = set(commands[command]._option_string_actions) | set(parser._option_string_actions)
                missing += [f"llmproof {command} {flag}" for flag in re.findall(r"(?<![\w-])(--?[a-zA-Z][\w-]*)", rest)
                            if flag not in known]
    assert not missing, missing
    assert len(seen) >= 10, seen  # the README's commands were found at all


def test_the_exit_codes_are_the_ones_the_readme_gives():
    text = " ".join(README.read_text(encoding="utf-8").split())
    for code, meaning in ((EXIT_OK, "HELD"), (EXIT_PROOF, "PROVEN"), (EXIT_STOPPED, "STOPPED"),
                          (EXIT_INTERRUPTED, "stopped with Ctrl+C")):
        assert f"`{code}` {meaning}" in text, (code, meaning)


def test_the_readme_says_before_anything_else_what_llmproof_does_not_protect_you_from():
    # D: llmproof runs the code it checks. A reader learns that before installing it, not in the Limits section.
    intro = " ".join(README.read_text(encoding="utf-8").split("\n## ", 1)[0].split())
    for words in ("not a sandbox", "best-effort", "raw sockets", "`ctypes`", "Go's `net.Dial`",
                  "macOS has no memory or process cap", "only in CI", "`--isolate`", "no network at all"):
        assert words in intro, words


def test_the_speed_figures_in_the_benchmark_readme_are_the_recorded_ones():
    # C8: each row of benchmarks/README.md's speed table names a version and a case; a measurement of them in
    # benchmarks/speed-results.json must have exactly its warm median and its two cold runs.
    import json

    readme, results = README.parent / "benchmarks" / "README.md", README.parent / "benchmarks" / "speed-results.json"
    if not readme.exists() or not results.exists():
        pytest.skip("the source archive has no benchmarks")
    records = json.loads(results.read_text(encoding="utf-8"))
    table = readme.read_text(encoding="utf-8").split("### Results, November 2026", 1)[1].split("\n\n", 2)[1]
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in table.splitlines()[2:]]
    assert len(rows) >= 5, table
    for version, case, warm, cold, _ in rows:
        rev = version[:7]  # each row starts with one
        cold_first, cold_last = (float(c.strip().removesuffix(" s")) for c in cold.split(","))
        assert any(r["llmproof"].startswith(rev) and r["case"] == case and r["warm median"] == float(warm.removesuffix(" s"))
                   and (r["cold first"], r["cold last"]) == (cold_first, cold_last) for r in records), (version, case)


def _results(name: str) -> dict:
    import json

    path = README.parent / "benchmarks" / "results" / name
    if not path.exists() or not (README.parent / "benchmarks" / "README.md").exists():
        pytest.skip("the source archive has no benchmarks")
    return json.loads(path.read_text(encoding="utf-8"))


def _section(text: str, heading: str) -> str:
    """The text under a heading, up to the next heading of its level or higher."""
    return text.split(heading + "\n", 1)[1].split("\n### ", 1)[0].split("\n## ", 1)[0]


def _swebench(data: dict) -> dict:
    """What the READMEs quote of a SWE-bench run's record. A flag is any kind of proof but a note of a gap in the
    tests (HARDENING.md, L4: the owner's rule of 15 November)."""
    ran = [case for case in data["cases"] if "not_run" not in case]
    notes = set(data["note_kinds"])

    def llmproof(side):
        kinds = [set(case["llmproof"][side] or ()) for case in ran]
        return sum(1 for k in kinds if k - notes), sum(1 for k in kinds if k and not k - notes)

    def other(tool, side):
        return sum(1 for case in ran if case[tool][side])

    n = len(ran)
    (wrong, wrong_notes), (fix, fix_notes) = llmproof("wrong"), llmproof("fix")
    rows = (f"| Wrong patches flagged | {wrong} of {n}, and {wrong_notes} notes of a gap in the tests | "
            f"{other('mutmut', 'wrong')} of {n} | {other('crosshair', 'wrong')} of {n} |",
            f"| Accepted fixes flagged | {fix} of {n}, and {fix_notes} notes of a gap in the tests | "
            f"{other('mutmut', 'fix')} of {n} | {other('crosshair', 'fix')} of {n} |")
    seconds = data["median_seconds"]
    return {"ran": ran, "n": n, "wrong": wrong, "wrong_notes": wrong_notes, "fix": fix, "fix_notes": fix_notes,
            "rows": rows, "mutmut": (other("mutmut", "wrong"), other("mutmut", "fix")),
            "crosshair": (other("crosshair", "wrong"), other("crosshair", "fix")),
            "time": f"| Median time per case | {seconds['llmproof']} s | {seconds['mutmut']} s | "
                    f"{seconds['crosshair']} s |"}


def test_the_swe_bench_figures_in_both_readmes_are_counted_from_the_recorded_results():
    # L6: every SWE-bench figure the READMEs quote is counted again from the record of the run it comes from:
    # benchmarks/results/swebench.json, the latest, quoted in both READMEs; swebench-0.1.0rc1.json, the release
    # candidate's, in its own section of benchmarks/README.md.
    benchmarks = (README.parent / "benchmarks" / "README.md").read_text(encoding="utf-8") \
        if (README.parent / "benchmarks" / "README.md").exists() else ""
    for name, heading in (("swebench.json", "### After 0.1.0, 16 December 2026"),
                          ("swebench-0.1.0rc1.json", "### At the release candidate, 14 December 2026")):
        run = _swebench(_results(name))
        section = _section(benchmarks, heading)
        for line in (*run["rows"], run["time"], f"{run['n']} ran"):
            assert line in section, (name, line)
    data = _results("swebench.json")
    run = _swebench(data)
    n, wrong, wrong_notes, fix, fix_notes = run["n"], run["wrong"], run["wrong_notes"], run["fix"], run["fix_notes"]
    readme = README.read_text(encoding="utf-8")
    for row in run["rows"]:
        assert row in readme, row
    assert re.search(rf"^\| Flags: [^|]+\| {wrong} \| {fix} \|$", readme, re.M)
    assert re.search(rf"^\| Notes: [^|]+\| {wrong_notes} \| {fix_notes} \|$", readme, re.M)
    assert f"llmproof also ran on {len(data['cases'])} SWE-bench Verified patches" in readme
    assert f"{n} ran." in readme
    # The prose around the comparison table quotes the same counts, and the time each tool had for a case.
    limit = re.search(r"^LIMIT = (\d+) ", (README.parent / "benchmarks" / "swebench.py").read_text(encoding="utf-8"),
                      re.M)
    assert limit, "benchmarks/swebench.py no longer sets LIMIT"
    assert (f"On {n} SWE-bench Verified patches that pass the official tests but are wrong (PatchDiff, 2025), each next "
            f"to its accepted fix, in SWE-bench's own containers, with the same tests and {limit[1]} seconds per case"
            in readme)
    words = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
    assert f"The limits: one benchmark, of {n} cases" in readme
    assert f"llmproof raised {words[fix]} flag{'' if fix == 1 else 's'} on the {n} accepted fixes" in readme
    assert f"mutmut flagged {run['mutmut'][0]} of the {n} wrong patches and {run['mutmut'][1]} of the {n} fixes" in readme
    assert f"CrossHair flagged {run['crosshair'][0]} and {run['crosshair'][1]}," in readme
    # The cases the README's bullets name, as the record has them: the flags that show what was wrong, sphinx-8593's
    # behaviour change and sympy-15017's change to the mutable array, whose wrong patches also break a test.
    cases = {case["task"]: case["llmproof"] for case in run["ran"]}
    shown = [task for task, found in cases.items() if "changed" in (found["wrong"] or ())]
    assert shown == ["CodeStory/sympy__sympy-15017", "LearnByInteract/sympy__sympy-15017",
                     "CodeStory/sphinx-doc__sphinx-8593"], shown
    assert f"Only llmproof's flags showed what was wrong, in {len(shown)} patches." in readme
    for agent in ("CodeStory", "LearnByInteract"):
        found = cases[f"{agent}/sympy__sympy-15017"]
        assert set(found["wrong"]) - set(data["note_kinds"]) == {"breaks", "changed"} and found["fix"] is None, found
    # The issue's own examples (--task-examples): reported apart, never counted, and quoted as the record has them.
    examples, after = data["task_examples"], _section(benchmarks, "### After 0.1.0, 16 December 2026")
    assert f"llmproof ran an example from the issue on {examples['ran_on']} of the {n} tasks." in after
    assert "No accepted fix gave what an issue shows, and no wrong patch left an example as it was" in after
    assert examples["gives_what_the_issue_shows"]["fix"] == examples["left_as_it_was"]["wrong"] == 0, examples


def test_the_real_repository_figures_in_both_readmes_are_counted_from_the_recorded_results():
    # L6: the same for the real repositories: benchmarks/results/real-repos.json. Batches 1 to 4 are the first 20
    # repositories, 5 and 6 the ten newer ones; a repository that could not be set up has no verdict to count.
    import statistics
    from collections import Counter

    data = _results("real-repos.json")
    readme = " ".join(README.read_text(encoding="utf-8").split())
    december = _section((README.parent / "benchmarks" / "README.md").read_text(encoding="utf-8"),
                        "### Results, 14 December 2026")
    for group, label in (([1, 2, 3, 4], "repository"), ([5, 6], "commit")):
        repos = [r for r in data["repos"] if r["batch"] in group]
        checked = [r for r in repos if r["verdict"] in ("proven", "held", "stopped")]
        verdicts, kinds = Counter(r["verdict"] for r in checked), Counter()
        for r in repos:
            kinds.update(r["findings"])
        assert set(kinds) <= {"changed", "untested"}, kinds  # the READMEs name only these two kinds
        planted, caught = sum(r["planted"] or 0 for r in repos), sum(r["caught"] or 0 for r in repos)
        counted = ", ".join(f"{verdicts[v]} {v.upper()}" for v in ("proven", "held", "stopped") if verdicts[v])
        assert f"| Verdicts | {counted}; {len(repos) - len(checked)} {label} could not be checked |" in december
        assert (f"| Findings | {sum(kinds.values())}: {kinds['changed']} behaviour changes, and {kinds['untested']} "
                f"changes no test covers |") in december
        assert f"| Planted bugs | {planted} in the AI-changed lines; the projects' own tests caught {caught} of them" \
            in december
        for r in repos:  # each repository's row: its verdict, and no number its record doesn't hold
            verdict = r["verdict"].upper() if r in checked else "not checked"
            row = re.search(rf"^\| {re.escape(r['repo'])} \| [^|]+ \| {verdict} \| (.+) \|$", december, re.M)
            assert row, r["repo"]
            counts = (r["planted"], r["caught"], r["functions"], r["inputs"], r["seconds"], *r["findings"].values())
            recorded = {str(count) for count in counts if count is not None}
            recorded.update(re.findall(r"\d+", f"{r.get('note') or ''} {r.get('why') or ''}"))
            for number in re.findall(r"\d[\d,]*\d|\d", row[1]):
                assert number.replace(",", "") in recorded, (r["repo"], number)
        if group == [1, 2, 3, 4]:
            seconds = sorted(r["seconds"] for r in checked)
            assert f"({round(100 * caught / planted)}%)" in december
            assert f"| Time per check | median {statistics.median(seconds):g} s, slowest {seconds[-1]} s |" in december
            assert f"{len(checked)} of them could still be checked" in readme
            assert f"the projects' own tests caught {caught} of the {planted} bugs llmproof planted" in readme
            assert f"llmproof proved {kinds['changed']} behaviour changes and {kinds['untested']} changes no test covers" \
                in readme
        else:
            gaps = [r for r in repos if r["findings"].get("untested")]
            assert (f"In the {len(repos)} newest, at the release candidate (14 December 2026), it found "
                    f"{kinds['untested']} real gaps in the projects' tests, in {len(gaps)} of them") in readme
            assert f"and {kinds['changed']} behaviour changes for a person to weigh" in readme
