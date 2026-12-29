# Testing llmproof

llmproof claims proof, so its own tests have to hold it to that. This file says what the tests cover, how to run
them, and how each gate in [HARDENING.md](HARDENING.md) is checked.

## Run the tests

```text
python -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"     # on Windows: .venv\Scripts\python
.venv/bin/python -m pytest
```

The whole suite takes about 30 minutes on a laptop (548 tests on 14 November 2026, 9 of them for other systems or
tools): most tests run llmproof on a small project, which starts real processes. The JavaScript and TypeScript tests need Node 22.18 or later, and the Go tests need Go on `PATH`; without
them, those tests are skipped and say why. So are the tests that need a real TypeScript, jiti or React, until
`npm ci --ignore-scripts` in `tests/js/` has installed them. The VS Code extension has tests of its own: `npm test` in
`vscode/`.

Each test session gets a temporary folder of its own, so nothing a test makes lands in your machine's temporary
folder. If a test leaves one of llmproof's workspaces behind there, the session fails.

## What the tests cover

| File | What it holds |
|---|---|
| `test_end_to_end.py` | llmproof on small projects, each a finding or a quiet change, including every false alarm found so far |
| `test_false_alarms.py` | The false-alarm corpus: every false alarm llmproof has raised, kept as a project in `false_alarms/`, checked with the command line's default settings. No proof of a gap in your tests may pin an exception there |
| `test_security.py` | Rules over everything the source archive ships: no `exec` or `eval` (not even as text), no shell, argument lists only, pinned actions, workflows that never put pull-request text into a script |
| `test_hardening.py` | Each control in SECURITY.md's threat model, with an attack: secrets in the environment and in reports, the network, links and junctions in `.llmproof/`, committed caches, sessions and histories |
| `test_files.py`, `test_programs.py` | What the code llmproof calls does to your machine: some 220 operations on files, each ending as it does for real and none reaching your files, and every way to start a program or end a process, none of which does |
| `test_jsguard.py` | The same three for JavaScript: some 490 operations on files, databases, programs, connections and signals, each done for real and under the guard, and whole checks that must leave your project as it was |
| `test_crash_fixes.py` | A change that only ends an accidental crash is said to fix it and is no finding, in Python, JavaScript and TypeScript, unless code of yours catches that error |
| `test_meant.py` | A new function that raises what its docstring, a comment, your tests, a caller or Python's protocols say it raises hasn't crashed, and a crash nobody wrote of, beside it, is still proven |
| `test_simpler.py` | The input a finding is shown on is the plainest that shows it: one value changes in every place that has it, changes that each hold are made together, and the type hints still allow it |
| `test_related.py` | Some of the inputs planned hold values that know one another, a key and its table, a text and its prefix, and a break behind such a lookup is proven |
| `test_shapes.py` | What the code reads of a parameter that says little of itself is learnt from calls with stand-ins, the inputs made of that get past the function's first line, a name only the new version reads is a break only where the change made it up, and a function that no input got through isn't counted as checked |
| `test_async.py` | What an `async` function, method or generator gives is waited for as llmproof calls it and in the test that proves a change to it, and nothing is said of a type it only promises |
| `test_told.py` | What a function tells the objects it is handed is recorded, compared and asserted: a mail, an SQL statement, a commit, the lines of a file, an awaited request. The same in other words is no change, and a call in the place of another is a note |
| `test_printed.py` | What a function prints is recorded as a terminal shows it, compared where printing is all it does, and asserted. A line on the way to something else, and one that goes to a log now, is a note |
| `test_written.py` | What a function leaves in files is read after each call, compared by what the files hold, and asserted. A file that only the change writes, or that says when it was written, is a note |
| `test_between_calls.py` | What one call leaves for the next, in a default, a cache or a set outside the function, is found by the same calls in the same order on both versions, and shown with the fewest calls it takes. A correct cache is held, and chance and the clock are told apart from it |
| `test_varying.py` | A function whose results hold an id, a time or a draw is compared but for those places, and a change beside them, or in what they look like, is proven by a test that holds on every call. What only chance decides is never a finding |
| `test_objects.py` | A change inside objects of your own classes is proven wherever they sit, in a list, in another object or in slots, by a test that asserts the places that differ. An attribute more, a private one kept another way, or one that became a property is no change |
| `test_raised.py` | What an error holds for the code that catches it, a status, a code or the name of a field, counts in Python and in JavaScript, and the proof asserts it. Its words, an id it makes up and one attribute more are no change |
| `test_hangs.py` | A call that never ends costs its own time and no more: the inputs that hold as much come last or are left out, all others are tried on both versions, a law that keeps breaking is asked no more, a note says on how many inputs a function was tried, and a call that ends as its run is being ended spoils nothing of what the run found |
| `test_many_findings.py` | One run proves as many findings as `--max-findings` says, names the functions that have more, and in Python the next goes on with them; one whose test proves nothing takes no other one's place |
| `test_around.py` | What a change does around a function's body, to its decorators, its class, an enum or a field's default, is a change of what uses it, and is proven by a call. A parameter by another name is the same parameter, and the calls that a new signature refuses are named |
| `test_inuse.py` | A class is tried as code uses it: the runs of calls made on one object show a change that only a filled one shows, the shortest of them is the finding, and the changed method that ran in it gets the blame |
| `test_inside.py` | What only an object itself can see, a private attribute or a cache, is no change while its methods say the same. A wrong one is proven by the call that gives it away, on the object where the changed code makes it |
| `test_defaults.py` | A call that leaves an argument out gets each version's own default, and so does an object of your class: a changed one is proven on such a call, and one moved into the code is no change |
| `test_jsuses.py` | Which functions a JavaScript change is checked through: those it edits, those it only deletes lines of, and those that use a constant, an import, a field or a private function it alters |
| `test_jstypes.py` | The inputs llmproof makes from TypeScript types: interfaces, aliases, enums and generics, found through each way a file can import one. TypeScript itself must accept every call, and the input a finding shows must be the least that shows it |
| `test_jsleft.py` | What a JavaScript call leaves in its arguments and its object, tells its callbacks, and gives inside objects of classes, errors, URLs and generators: each break is proven by a test that reads just that, and each correct rewrite is held |
| `test_jsprojects.py` | JavaScript projects as their build reads them: names given in `tsconfig.json`, stylesheets and pictures, and TypeScript and JSX compiled by the project's own `typescript` or `jiti` |
| `test_reach.py` | What your machine has running already, none of which a call reaches: a server that must see no connection, database drivers written in C, other applications, the screen, the keyboard, the clipboard |
| `test_commands.py`, `test_lacks.py`, `test_failures.py` | What is compared where nothing real happened: the programs a call asked for, what this machine lacks, a file that is missing, a program that fails |
| `test_limits.py` | What a process llmproof starts can do to the machine: an output flood, a memory hog, too many processes, a child that leaves its process group, Ctrl+C. Nothing a run starts may outlive it |
| `test_temp_leak.py` | Known bug K1: workspaces killed in every phase, 20 quick runs (500 with `LLMPROOF_LEAK_RUNS=500`), the sweep, `llmproof clean` |
| `test_comments.py` | The pull-request comment, the terminal and the GitHub Actions log, built from a hostile report |
| `test_agents.py` | The MCP server and the Claude Code hook |
| `test_install.py` | `llmproof install` and `uninstall` against existing settings |
| `test_properties.py` | Property tests (Hypothesis) on the diff parser, file-name guards, value recipes and input plans |
| `test_release_files.py` | What the wheel and the source archive hold, when `LLMPROOF_DIST` names a folder of built files (CI builds them) |
| `test_parts.py` | The parts CI runs these tests in, where all of them take longer than a job may: every test, once |
| `test_harness.py`, `test_mutate.py`, `test_render.py`, ... | The parts on their own |

## How a fix is made

1. Write the test first, and run it against the code as it is: it must fail, for the reason the bug gives.
2. Fix the code, and run the test again: it must pass.
3. Run the whole suite.
4. Commit the test and the fix together, one fix per commit, and tick the item in HARDENING.md with the commit.

A test is never weakened, skipped or deleted to make something pass. A false alarm gets a folder in
`tests/false_alarms/` before it is fixed.

## Evidence for the gates

| Gate | How it is checked |
|---|---|
| G1 | CI on every push to main, and every pull request, runs Linux (Python 3.9, 3.11, 3.13) with Node 24, the lint job, and the VS Code extension when it changes. Started by hand (Actions, ci, Run workflow), it adds Windows and macOS (3.13). Each runs the tests in parts, at once (`--part 1/4`). By hand: for a release commit, and for changes to code that runs on one system only. The full matrix (full.yml) runs on demand |
| G2 | The suite five times in random order, with warnings as errors |
| G3 | `ruff check src tests benchmarks` and `mypy src/llmproof` |
| G4 | `pytest --cov --cov-config=pyproject.toml --cov-report= --cov-fail-under=0` (named, so the processes the tests start get the settings too), then `python tests/coverage_copies.py` and `coverage report`: at least 92% overall (`fail_under`; CI measured 92.6% on 17 December), and every line of `redact.py`, `report.py`, `render.py`, `gitdiff.py` and `sandbox.py`: `coverage report --include="*/llmproof/sandbox.py" --fail-under=100`, as CI checks them. There each part of the tests measures what it runs, and the `coverage` job puts the parts together (`coverage combine`) and judges the whole. The measurement follows the processes the tests start (coverage's own `patch = ["_exit", "subprocess"]`, since pytest-cov 7 no longer does), where each check runs the harness and the plugin as copies in its workspace; `coverage_copies.py` counts those as `_harness.py`, `_files.py`, `_programs.py` and `_plugin.py`. Code that runs on one kind of system only is marked `# only on windows` (or posix, linux, macos): set `COVERAGE_ELSEWHERE` to the systems a measurement is not on (CI's Linux job: `windows|macos`; on Windows: `posix|linux|macos`), and their lines are left out |
| G5 | The `security` workflow: Bandit, pip-audit, CodeQL; `npm audit` in `vscode/`; `govulncheck` and `go vet` on `_goparse.go` |
| G6 | `test_temp_leak.py` and `test_limits.py` |
| G7 | The false-alarm corpus on every run; repeated benchmark runs compared |
| G8 | A scan of the whole git history for secrets and personal data |
