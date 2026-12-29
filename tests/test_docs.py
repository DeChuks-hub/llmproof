"""C8: what the README says llmproof does is what it does: its commands, flags and exit codes."""

from __future__ import annotations

import argparse
import ast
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


# Options of other programs that the README or a text of llmproof's names, and whose they are
OF_OTHERS = {"--cached": "git rm", "--force": "git push", "--git": "the first line of a git diff", "--with": "uvx and pipx", "--import": "node", "--test": "node", "--experimental-transform-types": "node"}


def _own_options() -> set[str]:
    known: set[str] = set()
    waiting: list = [cli._parser()]
    while waiting:
        parser = waiting.pop()
        known |= set(parser._option_string_actions)
        waiting += [one for action in parser._actions if isinstance(action, argparse._SubParsersAction) for one in action.choices.values()]
    return known


def _texts(path: Path) -> list[str]:
    """What a module may say: its texts, and the parts of those it fills in. Not its docstrings, which only its readers see, nor
    texts of one word: the arguments of the programs it starts."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    documented = [node.body[0] for node in ast.walk(tree) if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body]
    docs = {id(first.value) for first in documented if isinstance(first, ast.Expr)}
    return [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs
            and len(node.value.split()) > 1]


def test_every_option_that_llmproof_names_is_one_it_has():
    # --budget's help and the README sent people to --max-findings, and a note to --call-timeout: neither was ever an option (28 December 2026)
    known, named = _own_options(), {}
    package = Path(cli.__file__).parent
    for path in sorted(package.glob("*.py")):
        if path.name != "_programs.py":  # it holds what other programs' command lines look like
            for text in _texts(path):
                named.update({option: path.name for option in re.findall(r"(?:^|[\s(\"'`])(--[a-z][a-z-]*)", text)})
    named.update({option: "README.md" for option in re.findall(r"(?<![\w-])(--[a-z][a-z-]*)", README.read_text(encoding="utf-8"))})
    assert len(named) > 30, sorted(named)  # they were found at all
    assert {option: where for option, where in named.items() if option not in known and option not in OF_OTHERS} == {}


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

    def gaps(k):
        return f"{k} note{'' if k == 1 else 's'} of a gap in the tests"

    n = len(ran)
    (wrong, wrong_notes), (fix, fix_notes) = llmproof("wrong"), llmproof("fix")
    rows = (f"| Wrong patches flagged | {wrong} of {n}, and {gaps(wrong_notes)} | "
            f"{other('mutmut', 'wrong')} of {n} | {other('crosshair', 'wrong')} of {n} |",
            f"| Accepted fixes flagged | {fix} of {n}, and {gaps(fix_notes)} | "
            f"{other('mutmut', 'fix')} of {n} | {other('crosshair', 'fix')} of {n} |")
    seconds = data["median_seconds"]
    return {"ran": ran, "n": n, "wrong": wrong, "wrong_notes": wrong_notes, "fix": fix, "fix_notes": fix_notes,
            "rows": rows, "mutmut": (other("mutmut", "wrong"), other("mutmut", "fix")),
            "crosshair": (other("crosshair", "wrong"), other("crosshair", "fix")),
            "time": f"| Median time per case | {seconds['llmproof']} s | {seconds['mutmut']} s | "
                    f"{seconds['crosshair']} s |"}


def test_the_swe_bench_figures_in_both_readmes_are_counted_from_the_recorded_results():
    # L6: every SWE-bench figure the READMEs quote is counted again from the record of the run it comes from:
    # benchmarks/results/swebench.json, the latest, quoted in both READMEs; swebench-2026-12-21.json,
    # swebench-2026-12-16.json and swebench-0.1.0rc1.json, earlier runs, each in its own section of
    # benchmarks/README.md.
    import statistics

    benchmarks = (README.parent / "benchmarks" / "README.md").read_text(encoding="utf-8") \
        if (README.parent / "benchmarks" / "README.md").exists() else ""
    latest = "### After 0.2.0, 22 December 2026"
    for name, heading in (("swebench.json", latest), ("swebench-2026-12-21.json", "### After 0.1.0, 21 December 2026"),
                          ("swebench-2026-12-16.json", "### After 0.1.0, 16 December 2026"),
                          ("swebench-0.1.0rc1.json", "### At the release candidate, 14 December 2026")):
        run = _swebench(_results(name))
        section = _section(benchmarks, heading)
        for line in (*run["rows"], run["time"], f"{run['n']} ran"):
            assert line in section, (name, line)
        examples = _results(name).get("task_examples")  # the issue's own examples: reported apart, never counted
        if examples:
            assert f"llmproof ran an example from the issue on {examples['ran_on']} of the {run['n']} tasks." in section
            assert "No accepted fix gave what an issue shows, and no wrong patch left an example as it was" in section
            assert examples["gives_what_the_issue_shows"]["fix"] == examples["left_as_it_was"]["wrong"] == 0, examples
    data = _results("swebench.json")
    run = _swebench(data)
    n, wrong, wrong_notes, fix, fix_notes = run["n"], run["wrong"], run["wrong_notes"], run["fix"], run["fix_notes"]
    readme, after = README.read_text(encoding="utf-8"), _section(benchmarks, latest)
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
    # Each flag is a test of the project's that the patch breaks, as the record lists them: where llmproof found it
    # (given: a file SWE-bench runs; file N of M: the Nth of the other test files it chose), and whether PatchDiff
    # found the patch fails it too. A side lists the tests it breaks exactly when its kinds hold "breaks".
    notes = set(data["note_kinds"])
    flagged = [case for case in run["ran"] if set(case["llmproof"]["wrong"] or ()) - notes]
    for case in run["ran"]:
        for side in ("wrong", "fix"):
            assert bool(case["llmproof"]["breaks"][side]) == ("breaks" in (case["llmproof"][side] or ())), case["task"]
    assert flagged and all("breaks" in case["llmproof"]["wrong"] for case in flagged)

    def developer(case, where=("given", "other")):
        return {test for test, place, *_ in case.get("developer_tests", []) if place in where}

    def broken(case, outside=False):
        return [test for test, place in case["llmproof"]["breaks"]["wrong"] if not outside or place != "given"]

    positions = [int(place.split()[1]) for case in flagged for _, place in case["llmproof"]["breaks"]["wrong"]
                 if place != "given"]
    elsewhere = sum(1 for case in flagged if broken(case, outside=True))
    matched = [case for case in flagged if set(broken(case)) & developer(case)]
    hidden = sum(1 for case in matched if set(broken(case, outside=True)) & developer(case))
    changed = sum(1 for case in flagged if "changed" in case["llmproof"]["wrong"])
    ordinals = ("", "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth",
                "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth", "seventeenth",
                "eighteenth", "nineteenth", "twentieth", "twenty-first", "twenty-second", "twenty-third",
                "twenty-fourth", "twenty-fifth")
    for phrase in (f"Each of llmproof's {wrong} flags is a test the project already had, which the patch breaks.",
                   f"For {len(matched)} of the {wrong}, it is one of the tests PatchDiff found the patch fails, and for "
                   f"{hidden} of those it is in a file SWE-bench doesn't run",
                   f"The other {n - wrong} wrong patches break no test llmproof ran",
                   f"**{wrong} wrong patches break a test the project already had.**",
                   f"For {elsewhere} of the {wrong}, a test it found is in one of those, and none further down the list "
                   f"than the {ordinals[max(positions)]}.",
                   f"**For {len(matched)} of the {wrong}, a test llmproof found is one PatchDiff found the patch fails",
                   f"{hidden} of those {len(matched)} are in files SWE-bench doesn't run.",
                   f"**{changed} of the {wrong} also change behaviour the issue doesn't ask about,**"):
        assert phrase in readme, phrase
    for agent in ("CodeStory", "LearnByInteract"):  # the bullet on sympy-15017's two wrong patches
        found = next(case["llmproof"] for case in run["ran"] if case["task"] == f"{agent}/sympy__sympy-15017")
        assert set(found["wrong"]) - notes == {"breaks", "changed"} and found["fix"] is None, found
    for case in flagged:  # benchmarks/README.md's table: a row for each flag, showing a test PatchDiff found if any
        agent, instance = case["task"].split("/")
        breaks = [tuple(b) for b in case["llmproof"]["breaks"]["wrong"]]
        test, place = ([b for b in breaks if b[0] in developer(case) and b[1] != "given"]
                       or [b for b in breaks if b[0] in developer(case)] or breaks)[0]
        folder, rest = test.split("::", 1)
        more = f", and {len(breaks) - 1} more" if len(breaks) > 1 else ""
        where = "a file SWE-bench runs" if place == "given" else place.replace(" of ", " of the ") + " it chose"
        row = (f"| {instance.split('__', 1)[1]} ({agent}) | `{folder.rsplit('/', 1)[-1]}::{rest}`{more} | {where} | "
               f"{'yes' if test in developer(case) else 'no'} |")
        assert row in after, row
    assert sum(1 for line in after.splitlines() if re.match(r"\| \S+ \((CodeStory|LearnByInteract|OpenHands)\) \|", line)) \
        == len(flagged)
    with_test = [case for case in run["ran"] if developer(case)]
    out_of_sight = [case for case in with_test if developer(case, ("other",))]
    seen = sum(1 for case in out_of_sight if set(broken(case)) & developer(case, ("other",)))
    assert (f"Of the {n} that ran, PatchDiff found {len(with_test)} wrong by a developer test they fail and the accepted "
            f"fix passes, and {len(out_of_sight)} of them by one in a file SWE-bench doesn't run") in after
    assert f"llmproof found such a test for {seen} of those {len(out_of_sight)}." in after
    # What each developer test did run alone in the run, on the patch and on the base commit. llmproof's proof that
    # a change breaks a test needs one that fails on the patch and passes on the base: the claim is that it proved
    # such a test broken on each wrong patch that has one, and the wrong patches without a flag are those that
    # have none, or were judged wrong by hand.
    breaks_alone = "fails on the patch, passes on the old code"
    provable = [case for case in with_test if any(alone == breaks_alone for *_, alone in case["developer_tests"])]
    proved = [case for case in provable
              if {test for test, _, alone in case["developer_tests"] if alone == breaks_alone} & set(broken(case))]
    on = f"all {len(proved)}" if len(proved) == len(provable) else f"{len(proved)} of the {len(provable)}"
    assert (f"{len(provable)} wrong patches fail one of PatchDiff's tests as a proof needs it, run alone in the "
            f"task's container: on the patch, and not on the base commit. llmproof proved such a test broken on "
            f"{on}.") in readme
    tests = [(case, test, alone) for case in with_test for test, _, alone in case["developer_tests"]]
    alone_breaks = [(case, test) for case, test, alone in tests if alone == breaks_alone]
    assert (f"Run alone in the task's container, {len(alone_breaks)} of PatchDiff's {len(tests)} developer tests "
            f"fail on the patch and pass on the base commit, as llmproof's proof needs, on {len(provable)} wrong "
            f"patches. llmproof proved {sum(1 for case, test in alone_breaks if test in broken(case))} of those "
            f"{len(alone_breaks)} broken, and one at least on {on}.") in after
    unflagged = [case for case in run["ran"] if case not in flagged]
    by_hand = [case for case in unflagged if not case.get("developer_tests")]
    left = [case for case in unflagged if case.get("developer_tests")]
    assert (f"{len(by_hand)} were judged wrong by hand, in a way only the issue defines, and PatchDiff's tests for "
            f"the other {len(left)} ") in readme
    why = {"not found on either": "were added by the accepted fix", "fails on both": "fail on the base commit too",
           "passes on both": "pass on both versions in the task's container"}
    for case in left:  # each with one reason, named after its own: no proof of a broken test could use them
        outcomes = {alone for *_, alone in case["developer_tests"]}
        assert len(outcomes) == 1 and outcomes <= set(why), (case["task"], outcomes)
        assert f"{why[outcomes.pop()]} ({case['task'].split('__', 1)[1]})" in readme, case["task"]
    # The time: the median check, and the median run of the other test files, among the checks that ran some.
    had = [side["seconds"] for case in run["ran"] for side in case["llmproof"]["other_test_files"].values() if side]
    sweep, seconds = statistics.median(had), data["median_seconds"]["llmproof"]
    assert f"A check took a median of {seconds} s, and its run of the other test files a median of {sweep:g} s." \
        in readme
    assert (f"The other test files took a median of {sweep:g} s of a check, and a minute or more on "
            f"{sum(1 for s in had if s >= 60)} of the {len(had)} checks that ran some,") in after
    assert f"so a check took a median of {seconds} s, where it was " in after


# Each kind of finding a real-repositories table counts, in the words both READMEs use, singular and plural
_REAL_KINDS = {"changed": ("behaviour change", "behaviour changes"),
               "untested": ("change no test covers", "changes no test covers"),
               "weak-tests": ("planted bug the tests miss", "planted bugs the tests miss"),
               "cant-fail": ("new test that can't fail", "new tests that can't fail")}


def _real_section(data: dict, section: str, groups) -> dict:
    """Checks a section of benchmarks/README.md against a real-repositories record, group by group. Each group's
    summary table starts with an empty header (| | |), and its part of the section runs from there to the next
    group's table: the group's summary lines and each of its repositories' rows must be in that part. Returns
    {group: (repos, checked, kinds, planted, caught)} for the READMEs."""
    import statistics
    from collections import Counter

    parts = section.split("\n| | |\n")[1:]
    assert len(parts) == len(groups), f"{len(parts)} summary tables for {len(groups)} groups"
    counted: dict = {}
    for (group, label), part in zip(groups, parts):
        repos = [r for r in data["repos"] if r["batch"] in group]
        checked = [r for r in repos if r["verdict"] in ("proven", "held", "stopped")]
        verdicts, kinds = Counter(r["verdict"] for r in checked), Counter()
        for r in repos:
            kinds.update(r["findings"])
        assert set(kinds) <= set(_REAL_KINDS), kinds  # the READMEs name only these
        planted, caught = sum(r["planted"] or 0 for r in repos), sum(r["caught"] or 0 for r in repos)
        said = ", ".join(f"{verdicts[v]} {v.upper()}" for v in ("proven", "held", "stopped") if verdicts[v])
        missed = len(repos) - len(checked)
        plural = {"repository": "repositories", "commit": "commits"}[label] if missed > 1 else label
        said += f"; {missed} {plural} could not be checked" if missed else ""
        assert f"| Verdicts | {said} |" in part, said
        named = [_real_kind(kinds, k) for k in _REAL_KINDS if kinds[k]]
        listed = ", ".join(named[:-1]) + ", and " + named[-1] if len(named) > 1 else "".join(named)
        assert (f"| Findings | {sum(kinds.values())}: {listed} |" if named else "| Findings | none |") in part, listed
        if planted:
            assert f"| Planted bugs | {planted} in the AI-changed lines; the projects' own tests caught {caught} of them" \
                in part
        else:  # JavaScript, TypeScript and Go: llmproof plants bugs in Python only so far
            assert "| Planted bugs | none: llmproof plants bugs in Python code only so far |" in part
        if "| Time per check |" in part:
            seconds = sorted(r["seconds"] for r in checked)
            assert f"| Time per check | median {statistics.median(seconds):g} s, slowest {seconds[-1]} s |" in part
        for r in repos:  # each repository's row: its verdict, and no number its record doesn't hold
            verdict = r["verdict"].upper() if r in checked else "not checked"
            row = re.search(rf"^\| {re.escape(r['repo'])} \| [^|]+ \| {verdict} \| (.+) \|$", part, re.M)
            assert row, r["repo"]
            counts = (r["planted"], r["caught"], r["functions"], r["inputs"], r["seconds"], *r["findings"].values())
            recorded = {str(count) for count in counts if count is not None}
            recorded.update(re.findall(r"\d+", f"{r.get('note') or ''} {r.get('why') or ''}"))
            for number in re.findall(r"\d[\d,]*\d|\d", row[1]):
                assert number.replace(",", "") in recorded, (r["repo"], number)
        counted[tuple(group)] = (repos, checked, kinds, planted, caught)
    return counted


def _real_kind(kinds, kind: str) -> str:
    """'3 behaviour changes', '1 planted bug the tests miss': a count of findings in the READMEs' words."""
    return f"{kinds[kind]} {_REAL_KINDS[kind][kinds[kind] != 1]}"


def test_the_real_repository_figures_in_both_readmes_are_counted_from_the_recorded_results():
    # L6: the same for the real repositories: benchmarks/results/real-repos.json, from the run at 0.2.0's code
    # (22 December). Batches 1 to 4 are the first 20 repositories, 5 and 6 the ten newer ones, 7 and 8 ten in
    # JavaScript and TypeScript, 9 and 10 ten in Go; a repository that could not be set up has no verdict to count.
    # The release candidate's run (14 December) is kept as real-repos-0.1.0rc1.json, and its section still matches.
    benchmarks = (README.parent / "benchmarks" / "README.md").read_text(encoding="utf-8")
    old = _section(benchmarks, "### Results, 14 December 2026")
    _real_section(_results("real-repos-0.1.0rc1.json"), old, (([1, 2, 3, 4], "repository"), ([5, 6], "commit")))
    assert "| Time per check |" in old.split("\n| | |\n")[1]
    section = _section(benchmarks, "### Results, 22 December 2026")
    new = _real_section(_results("real-repos.json"), section, (([1, 2, 3, 4], "repository"), ([5, 6], "commit"),
                                                                ([7, 8], "commit"), ([9, 10], "commit")))
    assert section.count("| Time per check |") == 4  # every group's, each checked against its record above
    readme = " ".join(README.read_text(encoding="utf-8").split())
    repos, checked, kinds, planted, caught = new[(1, 2, 3, 4)]
    assert (f"| Planted bugs | {planted} in the AI-changed lines; the projects' own tests caught {caught} of them "
            f"({round(100 * caught / planted)}%) |") in section
    assert f"{len(checked)} of them could still be checked" in readme
    assert f"the projects' own tests caught {caught} of the {planted} bugs llmproof planted" in readme
    assert set(kinds) <= {"changed", "untested", "weak-tests"}, kinds  # the kinds the README's sentence names
    assert (f"llmproof proved {_real_kind(kinds, 'changed')}, and found {_real_kind(kinds, 'untested')} and "
            f"{_real_kind(kinds, 'weak-tests')}") in readme
    repos, checked, kinds, planted, caught = new[(5, 6)]
    gaps = [r for r in repos if r["findings"].get("untested")]
    found = [f"{_real_kind(kinds, 'untested')} (in {len(gaps)} of them)",
             *[_real_kind(kinds, k) for k in ("weak-tests", "cant-fail") if kinds[k]]]
    assert (f"In the {len(repos)} newest, at 0.2.0's code (22 December 2026), it found "
            f"{', '.join(found[:-1]) + ' and ' + found[-1] if len(found) > 1 else found[0]}, each with a test that "
            f"closes it, and {_real_kind(kinds, 'changed')} for a person to weigh") in readme
    changed = sum(new[group][2]["changed"] for group in ((7, 8), (9, 10)))
    others = [k for group in ((7, 8), (9, 10)) for k in new[group][2] if k != "changed"]
    assert not others, others  # the README's sentence names behaviour changes only
    assert (f"ten AI-written commits in public JavaScript and TypeScript projects and ten in Go projects, and found "
            f"{changed} real behaviour {'change' if changed == 1 else 'changes'}") in readme
