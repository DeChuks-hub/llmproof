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
