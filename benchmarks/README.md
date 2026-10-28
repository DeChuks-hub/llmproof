# Benchmarks

This folder holds the tools that measure llmproof on patches whose correctness is already known. It does not hold the data.

The questions it answers:
- **Catch rate:** how many buggy patches llmproof proves wrong. A buggy patch is one that passes the project's tests but is wrong.
- **False alarms:** how many correct patches llmproof reports anything for.
- **Time:** how long a patch takes to check.

## Try it offline

```text
python benchmarks/sample/make_sample.py
python benchmarks/bench.py benchmarks/sample/build/cases.jsonl --out sample-results.jsonl
```

The sample is a small shop project with three patches, each passing the project's own tests. Two are buggy, the kind an AI agent writes: a moved boundary, and a changed rule the tests never check. The third is a correct refactor.

## Run it on real patches

Write one JSON line per patch:

```json
{"id": "proj-17", "repo": "https://github.com/owner/project", "base": "<commit>", "patch": "patches/proj-17.diff",
 "expected": "buggy", "intent": "the issue text", "python": "/venvs/proj/bin/python", "tests": ["tests/test_x.py"]}
```

- **`expected`:** `buggy` or `correct`.
- **`python`:** an interpreter with the project's dependencies installed.
- **`intent`:** the issue or task the patch was written for. llmproof uses it the way it uses a pull request's description.

Good sources of known-buggy patches are the published studies of SWE-bench patches that pass the tests but are wrong. Pair each one with the project's accepted fix as a correct case. Then a false alarm costs llmproof as much as a missed bug.

Publish the cases file, the results file and the summary together, so anyone can rerun the numbers.

## Real repositories

`realrepos.py` runs llmproof on 20 public Python repositories, each at a commit an AI tool wrote, against the commit before it. The intent comes from the commit message, as it would on the developer's machine. The repositories and their commits are in `real-repos.json`.

How they were picked on 2026-10-28, by rules applied in order, so the set isn't hand-chosen:
1. **Found by GitHub search:** repositories with an agent instruction file (`CLAUDE.md`, `AGENTS.md`, `.cursorrules` or `GEMINI.md`), then merged pull requests opened by Copilot's coding agent or by Devin.
2. **Kept if** the repository is public, Python, not archived or a fork, has at least 10 stars, is at most 30 MB, has test files, and has no GPU, machine-learning or browser stack among its dependencies (those cost too many minutes to install).
3. **The commit:** the newest one an AI tool is credited with (a co-author line, or an agent's pull request) that changes the code of an existing function or method in a non-test Python file, not just its docstring. This is judged by parsing both versions of the file; nothing from the repository is run to pick it.
4. **The 20 with the most stars**, in four batches of five.

**Running them.** The repositories run in GitHub Actions, never on your machine, because their setup scripts and tests are strangers' code. In the repository's **Actions** tab, choose **real-repos**, then **Run workflow**, and pick a batch. `.github/workflows/real-repos.yml` gives each repository its own throwaway machine, with a token that has no permissions and no secrets. The batch's table appears on the run's summary page, and `summary.json` is attached to the run.

Each check uses the settings of llmproof's Claude Code hook: 150 inputs per function, at most 20 planted bugs, and five minutes for the test suite. It runs on Python 3.13, or on the newest version the project's `requires-python` allows. `realrepos.py` installs what the project declares for its tests: test and dev extras, dependency groups, requirement files, and the same from a sub-folder project that holds a changed file.
