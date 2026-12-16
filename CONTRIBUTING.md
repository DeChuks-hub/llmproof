# Contributing to llmproof

llmproof reports a bug only when it has a test that proves it. A false alarm costs more than a missed bug, so
the most useful thing you can send is a false alarm: a finding whose test fails for a reason that isn't a bug.

## Report a false alarm

Open an issue with the **False alarm** form. It asks for:

- the change llmproof checked: the base commit and the diff, or a small project that shows it;
- the finding, and its test file from `.llmproof/findings/`;
- why the finding isn't a bug: what the change meant to do, or why the input can't happen.

A false alarm becomes a case in [`tests/false_alarms/`](tests/false_alarms/README.md) before it is fixed:
`base/`, `new/` and `case.json`, checked on every CI run from then on.

## Report a security problem

Not in an issue. Use GitHub's private vulnerability reporting, as [SECURITY.md](SECURITY.md) says. SECURITY.md
also says what llmproof protects against and what it doesn't: it runs the code it checks, and it is not a sandbox.

## Change the code

Set up as [TESTING.md](TESTING.md) says. Then, for every fix:

1. Write the test first, and run it against the code as it is: it must fail, for the reason the bug gives.
2. Fix the code. The test passes, and so does the whole suite (`python -m pytest`).
3. Commit the test and the fix together: one fix per commit.

The rules every change keeps, each checked by a test:

- **Standard library only** at run time. The harness and the pytest plugin run inside your project's own Python,
  from 3.9 on.
- **No code as text.** No `exec`, `eval`, `compile` or `__import__`, no `shell=`, and no `python -c`: code
  llmproof runs is written to a file and the file is run, with an argument list (`tests/test_security.py`).
- **Expected values come from running code,** the old version, the new one or a crash, never from a guess.
- **Every finding is proven twice,** in fresh processes, before it is reported.
- **A test is never weakened, skipped or deleted** to make something pass, and a warning is never silenced
  without a written reason.

`ruff check src tests benchmarks` and `mypy src/llmproof` must stay clean, and mypy as it reads the code on the other systems too (`--platform win32`, `--platform linux`, `--platform darwin`): CI's lint job runs all three.

## Questions and ideas

Open an issue with the **Idea** form. Say what you checked, what llmproof said, and what you expected it to say.
