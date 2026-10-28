# llmproof

**Proof, not opinions, for AI-written code.**

[![ci](https://github.com/DeChuks-hub/llmproof/actions/workflows/ci.yml/badge.svg)](https://github.com/DeChuks-hub/llmproof/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)

AI coding agents write code, and tests, that look right but aren't. Review bots answer with opinions you still have to check.

llmproof answers with tests. Every finding is a small pytest file that fails on your code. It comes with the input that breaks the code and the command that runs it. If llmproof cannot write a failing test, it reports nothing.

## Try it in a minute

llmproof is not on PyPI yet. Install it from GitHub, together with pytest:

```text
pip install "git+https://github.com/DeChuks-hub/llmproof" pytest
llmproof demo
```

The demo builds a small shop project and makes an AI-style change to it: "accept discounts as percentages". The same change quietly moves the bulk-order boundary and adds a helper that crashes on an empty list. The project's own tests still pass. The demo needs no API key and no network.

```text
1. Behaviour changed: shop.pricing.bulk_price  (shop/pricing.py:13)
   input       bulk_price(2.5, 10)
   before      returned 22.5
   now         returned 25.0
   differs on  3 of 200 inputs tried
   your tests  no test checks the new behaviour: 2 planted bugs in it went unnoticed
   test        .llmproof/findings/test_bulk_price_changed.py
   run         python -m pytest .llmproof/findings/test_bulk_price_changed.py
   checked     fails on your code, passes on f06dadf

3. Crashes on a valid input: shop.pricing.average_order  (shop/pricing.py:23)
   input          average_order([])
   now            raised ZeroDivisionError: division by zero
   why it counts  every argument matches the function's type hints
   checked        fails on your code with ZeroDivisionError

4. Your tests miss a bug: shop.pricing.apply_discount  (shop/pricing.py:6)
   bug           line 6: `if rate > 1:` -> `if rate >= 1:`
   your tests    2 tests run this line and pass with the bug
   catch         apply_discount(2.5, 1.0) returned 0.0
   with the bug  returned 2.48
   checked       passes on your code, fails with the bug

8 proofs found. Tried 600 inputs and 17 planted bugs (7 caught by your tests) in 37.3s.
```

Each finding is an ordinary test that you can read, run and keep:

```python
from shop.pricing import bulk_price


def test_bulk_price_changed():
    assert bulk_price(2.5, 10) == 22.5
```

## What it finds

| Finding | What happened | The test it writes |
|---|---|---|
| **Behaviour changed** | The old and new versions of a function give different results for the same input. | Pins the old result. It fails on your code and passes on the base commit. If you meant the change, delete the test. |
| **Crashes on a valid input** | A new function raises an accidental error, such as `IndexError`, `KeyError`, `ZeroDivisionError` or `TypeError`. The input matches every type hint. A deliberate `raise` doesn't count. | Makes the call. It fails on your code. |
| **Returns a type it does not declare** | A new function is annotated `-> int` but returns `None`, or returns a `list[str]` that holds an `int`. | Checks the type of the result. It fails on your code. |
| **Your tests miss a bug** | llmproof planted a small bug in a changed line, and your tests still passed. Examples: a moved boundary, a flipped condition, a swapped operator. | Passes on your code and fails with the bug. Add it to your tests. |
| **No test covers this change** | No test runs the changed line at all. | A test that catches a bug in that line. |

## How it works

1. **Read the diff.** llmproof finds the functions your change touched.
   - It also checks functions that use a module-level constant you changed.
   - It skips edits that only touch docstrings or comments.
2. **Call each function a few hundred times.** First comes a typical call, then edge cases, then seeded random inputs.
   - The edge cases include the code's own constants and their neighbours: `quantity >= 10` gets 9, 10 and 11.
   - Inputs are built from the type hints. That covers numbers, strings, containers, `Optional` and unions, enums, dataclasses, `Decimal`, dates and paths, plus any class it can build from its constructor.
3. **Replay the same inputs on the old version.** The base commit is exported with `git archive` into a temporary folder.
   - Any difference in behaviour is a behaviour change.
   - New functions are checked for crashes, and for return values that break their own annotations.
4. **Plant bugs in the changed lines, and run your tests against each one.** Only the tests that reach the changed line run, so this stays fast.
   - For each bug your tests miss, llmproof looks for an input where the bug changes the result.
   - It picks tests greedily, so one test catches as many planted bugs as it can.
   - A bug that changes nothing is probably harmless, and is not reported.
5. **Write the tests, and run them.** A finding is reported only if its test behaves as claimed. Either it fails on your code (and passes on the old version), or it passes on your code and fails with the bug. Everything else is dropped.

### Rules it never breaks

- **The expected value in every test comes from running real code.** It comes from the old version, your current code, or the crash itself, never from a model's guess. So a finding can't be a wrong test that fails for the wrong reason.
- **It never edits your files.** Python's own import machinery loads planted bugs from temporary files. The only thing llmproof writes into your project is `.llmproof/findings/`.
- **It skips functions that give different answers to the same question.** Every input is called twice, which catches randomness, the clock and shared state.
- **It needs no dependencies, no API key and no network.** The harness runs in your project's own Python.

## Use it

```text
llmproof check                     # your uncommitted changes, against HEAD
llmproof check --base origin/main  # a branch, against where it left main
llmproof check --no-mutants        # faster: no planted bugs
llmproof check --json              # for tools and agents
```

- **What it compares:** with no `--base`, uncommitted Python changes are compared with `HEAD`, and a clean branch with the point where it left `main`.
- **Which Python runs your tests:** the active virtualenv, else `./.venv`, else the one running llmproof. `--python` picks another.
- **Options:** `llmproof check --help` lists them all.
- **Exit codes:** `0` means no proof of a bug was found, `1` at least one proof, and `2` that the check could not run.

Add `.llmproof/` to your `.gitignore`, or move the tests you want to keep into your test suite.

### In Claude Code

To give the agent llmproof as a tool:

```text
claude mcp add llmproof -- llmproof mcp
```

To stop the agent saying "done" while llmproof has proof, add a Stop hook to `.claude/settings.json`:

```json
{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "llmproof hook"}]}]}}
```

When the agent tries to finish, the hook checks the change and hands any findings back to the agent to fix. If the same findings remain after a retry, the hook lets the agent stop. That way a bug the agent can't fix never traps it in a loop.

### In CI

```yaml
- run: pip install "git+https://github.com/DeChuks-hub/llmproof" pytest
- run: llmproof check --base origin/main
```

The job fails when llmproof has proof. A GitHub Action that posts the failing tests as a pull-request comment is next.

## How it differs from other tools

- **AI review bots** read the diff and leave opinions. You still have to work out which ones are true.
- **AI test generators** write tests that pass on your current code. If that code has a bug, the tests lock it in.
- **Mutation testers** score your whole suite and list the bugs that survive it. Then you write the tests yourself, and filter out the survivors that change nothing.
- **LLM edge-case runners** run tests that a model wrote. Each verdict is only as right as the model's idea of the expected value.

llmproof looks only at what you changed. Its expected values come from running code. For every bug your tests miss, it gives you the test that catches it.

## Limits

- **Python only for now.** TypeScript is planned.
- **Some functions are skipped,** with a note saying why. These are properties, methods of nested classes, functions that need a callback or an open file, and methods of classes llmproof can't build.
- **Guessed types are handled carefully.** When a parameter has no type hint, llmproof guesses from its default value and its name. On those inputs, behaviour is compared only where the old code accepted the input.
- **No proof is not a guarantee.** "No proof of a bug found" means only that a few hundred inputs and a few dozen planted bugs found nothing.
- **It is not a sandbox.** It runs your code with your permissions. See [SECURITY.md](SECURITY.md).

## Development

```text
python -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"     # on Windows: .venv\Scripts\python
.venv/bin/python -m pytest
```

The tests include:
- llmproof's own security rules (`tests/test_security.py`);
- an end-to-end run of the demo that checks every reported test does what the report says.

## License

MIT
