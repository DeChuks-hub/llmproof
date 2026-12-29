# llmproof

**Proof, not opinions, for AI-written code.** llmproof checks what an AI agent changed, and reports a problem only when it has a failing test that proves it.

[![ci](https://github.com/DeChuks-hub/llmproof/actions/workflows/ci.yml/badge.svg)](https://github.com/DeChuks-hub/llmproof/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)

<!-- The 25-second demo of the loop goes here once it is recorded: an agent's change with a quiet bug, llmproof's
failing test before the agent can say "done", the fix, the test passing. -->

AI coding agents write code, and tests, that look right but aren't. Review bots answer with opinions you still have to check.

llmproof answers with tests, for Python, JavaScript, TypeScript and Go. Every finding is a small test file (pytest, `node:test` or `go test`), and llmproof has run it twice before you see it. It comes with the input that breaks the code, the line the input runs, and the command that runs the test. If llmproof cannot write such a test, it reports nothing. The verdict is one word:

- **PROVEN:** at least one finding, with the tests that show it.
- **HELD:** no proof was found. llmproof says exactly how much it tried. This is a measured absence, never a guarantee.
- **STOPPED:** the check could not run, and llmproof says why.

**Run it only on code you would run your own tests on, or with `--isolate`.** llmproof runs the code it checks, with your permissions: on its own, it is not a sandbox. Secret-looking environment variables never reach that code, and its network calls are blocked, but only best-effort: Python's and Node's connections, and programs that heed proxy settings, stay on this machine, while code that opens its own connections (raw sockets, `ctypes`, Go's `net.Dial`) gets through. The Python, JavaScript and TypeScript functions it calls change copies of your files, never the files themselves; the programs they ask for don't start; and they can't reach what runs on your machine already, such as a local database server. With `--isolate`, on Linux and Windows, the code runs in the system's own sandbox instead: no network at all, writes only in llmproof's temporary folder, and your home folder out of its reach. Every process has a time limit, and on Windows and Linux a memory and process cap too; macOS has no memory or process cap, and no `--isolate` yet. Check strangers' pull requests with `--isolate`, or only in CI. [SECURITY.md](SECURITY.md) has the details.

## Try it in a minute

```text
pip install llmproof pytest
llmproof demo
```

With uv there is nothing to install first: `uvx --with pytest llmproof demo`. llmproof itself needs nothing beyond Python 3.9; pytest runs its proofs.

The demo builds a small shop project and hands an AI agent's change to llmproof. The task was "apply_discount: accept discounts given as percentages". The change does that. It also quietly moves the bulk-order boundary, and adds a helper that crashes on an empty list. The agent's own new test passes, but it can't fail. The demo needs no API key and no network.

```text
1. Behaviour changed: shop.pricing.bulk_price  (shop/pricing.py:13)
   input       bulk_price(2.5, 10)
   before      returned 22.5
   now         returned 25.0
   your tests  no test checks the new behaviour: 2 planted bugs in it went unnoticed
   suspect     shop/pricing.py:16  if quantity > 10:
   test        .llmproof/findings/test_bulk_price_changed.py
   run         python -m pytest .llmproof/findings/test_bulk_price_changed.py
   checked     fails on your code (2 fresh runs), passes on d045462

3. Your new test can't fail: shop.pricing.apply_discount  (shop/pricing.py:4)
   your test  tests/test_pricing.py::test_apply_discount_accepts_percentages
   old code   it passes there too, so it cannot catch this change
   input      apply_discount(2.5, 20.0)
   before     raised ValueError: rate must be between 0 and 1
   now        returned 2.0
   checked    passes on your code (2 fresh runs), fails on d045462

4. Your tests miss a bug: shop.pricing.apply_discount  (shop/pricing.py:6)
   bug           line 6: `if rate > 1:` -> `if rate >= 1:`
   your tests    3 tests run this line and pass with the bug
   catch         apply_discount(2.5, 1.0) returned 0.0
   with the bug  returned 2.48
   checked       passes on your code (2 fresh runs), fails with the bug

Asked for, so not counted (the intent names these functions):
   shop.pricing.apply_discount: apply_discount(2.5, 2.5) raised ValueError before; now it returns 2.44

PROVEN: 8 proofs, each a test llmproof ran. Tried 600 inputs and 17 planted bugs (7 caught by your tests) in 23.1s.
```

Each finding is an ordinary test that you can read, run and keep:

```python
from shop.pricing import bulk_price


def test_bulk_price_changed():
    assert bulk_price(2.5, 10) == 22.5
```

## In the agent loop

`llmproof install claude` gives Claude Code a Stop hook. Before the agent says "done", llmproof checks its change, and if it has proof, the agent gets the failing test and the input that breaks the code, and keeps working. The agent never waits more than 10 seconds: a slower check goes on in the background, and its proof wakes the agent when it is ready. Other agents call llmproof through its MCP server, and CI runs it as a GitHub Action. [Use it](#use-it) has the details.

## Real catches

### A Windows-only switch no test could see

[llmshift](https://github.com/DeChuks-hub/llmshift), an earlier tool by the same author, reads a config file that can name programs to run. So on Windows it searches a folder outside your home directory only up to that folder's git root. One line switches the rule on:

```python
def _windows_rules() -> bool:
    return os.name == "nt"
```

llmproof planted bugs in that line. On Windows, all 173 tests that run it still passed:
- The one test of the Windows rule replaced the switch with `lambda: True`.
- Every other test runs inside the home folder, where the rule never applies.

Linux and macOS CI would catch a flipped switch. A switch that is always off, such as `return None` or a typo like `sys.platform == "nt"`, would pass every job, and quietly drop the protection on Windows. llmproof's report came with a test that catches the bug, and llmshift fixed it in [5d2cd5b](https://github.com/DeChuks-hub/llmshift/commit/5d2cd5b) with a test that keeps the real switch.

### AI-written commits in public projects

llmproof checked recent commits that AI tools wrote in 30 public Python repositories, on GitHub's throwaway machines with no token. In the 10 newest, at 0.2.0's code (22 December 2026), it found 10 changes no test covers (in 2 of them), 1 planted bug the tests miss and 1 new test that can't fail, each with a test that closes it, and 3 behaviour changes for a person to weigh against what each commit meant to do. One of those commits could no longer be checked. The same run checked 20 commits in JavaScript, TypeScript and Go projects ([Languages](#languages)). Every repository, and what each run taught llmproof, is in [the benchmarks](benchmarks/README.md#results-22-december-2026).

## How it compares

On 27 SWE-bench Verified patches that pass the official tests but are wrong (PatchDiff, 2025), each next to its accepted fix, in SWE-bench's own containers, with the same tests and 240 seconds per case:

| | llmproof | mutmut | CrossHair |
|---|---|---|---|
| Wrong patches flagged | 21 of 27, and 1 note of a gap in the tests | 21 of 27 | 3 of 27 |
| Accepted fixes flagged | 0 of 27, and 1 note of a gap in the tests | 11 of 27 | 3 of 27 |
| What a flag comes with | a test that fails on the patch and passes on the base, twice each way | how many planted bugs survived | an input where the versions differ |

Each of llmproof's 21 flags is a test the project already had, which the patch breaks. For 18 of the 21, it is one of the tests PatchDiff found the patch fails, and for 17 of those it is in a file SWE-bench doesn't run: llmproof chose it among the project's other tests. 18 wrong patches fail one of PatchDiff's tests as a proof needs it, run alone in the task's container: on the patch, and not on the base commit. llmproof proved such a test broken on all 18. llmproof raised no flags on the 27 accepted fixes: the same search found no test a fix breaks. mutmut's flags say the tests are weak, which is true of right and wrong patches alike.

The limits: one benchmark, of 27 cases, most of them sympy. The other 6 wrong patches break no test llmproof ran: 3 were judged wrong by hand, in a way only the issue defines, and PatchDiff's tests for the other 3 pass on both versions in the task's container (sympy-13031), were added by the accepted fix (sympy-19346), or fail on the base commit too (requests-2317). No tool here knows what the issue expects. A check took a median of 81 s, and its run of the other test files a median of 54 s. [Benchmarks](#benchmarks) has the method, each case, and how to run all three.

## What it finds

| Finding | What happened | The test it writes |
|---|---|---|
| **Your change breaks one of your tests** | One of your tests passes on the base commit and fails on the change, twice each way in fresh processes. So does a test file, or a `conftest.py`, that loads on the base commit and can't on the change: none of its tests can run. What breaks it needn't be a function: a data file your code reads, a template, a fixture and pytest's settings count too, and so does code a test starts in a process of its own. llmproof then runs the test in a copy of the base commit, where it must pass twice, and there again with your change laid over it, where it must fail twice. Tests the change itself wrote or edited don't count, nor do tests that fail on the base commit too. When only some of your tests run (`--tests`), llmproof also runs up to 25 of your other test files likeliest to use the changed code (see `--related-tests`), and a test there counts the same way. When more than 10 tests fail, one run on the base commit picks out those that pass there, so a test the change breaks isn't lost among tests a missing package fails on both versions; it checks the first 10 of those. A test that reached for another machine, which llmproof doesn't let your code do, is left out too: with a network, it may well pass. The notes name each failing test llmproof leaves out and why (`stats.left_out` lists them all), and say a test already fails only when it fails on the base commit too. | None: your own test is the proof, run by its id. If the change is what you wanted, update the test. |
| **Breaks a caller it didn't update** | Code your change didn't touch uses a name it removed (a function, an import, a method, a field, a whole module), or calls a function, a method or a class in a way its new version doesn't take: a parameter it now must have, a renamed keyword, a new parameter in the middle, a function made `async`. llmproof runs that code on both versions and counts it only where it worked before and doesn't now. One finding is written for each thing the change took away, and names the rest of your code that uses it. Code that can do without the name, in a `try` that catches the error, doesn't count. | Makes the call, or imports the module. It fails on your code and passes on the base commit. |
| **Behaviour changed** | The old and new versions of a function give different results for the same input, and the intent doesn't ask for that. An input on which the old version crashed by accident, as `average([])` that divided by zero, isn't one: the report says what the change fixed there, and counts nothing. This includes a changed module that no longer imports, such as a package whose `__init__` imports a helper the change deleted, or a module that now imports a package that isn't installed and that no dependency file of yours asks for. | Pins the old result, or imports the module. It fails on your code and passes on the base commit. |
| **Breaks a law the old code kept** | The old version kept a law on every input it applied to, and the new version breaks it, even where the intent asks for the change. The laws: applied again to its own result, the function changes nothing more (`normalize(normalize(x)) == normalize(x)`); a function beside it undoes it (`loads(dumps(x)) == x`, `from_dict` and `to_dict`); two objects built alike are equal and hash alike; two objects that compare equal hash alike; the order of its first two arguments makes no difference; it leaves the arguments it is handed as it found them. | Checks the law on that input. It fails on your code and passes on the base commit. |
| **Crashes on a valid input** | A new function raises an accidental error, such as `IndexError`, `KeyError`, `ZeroDivisionError` or `TypeError`. The input matches every type hint. A deliberate `raise` doesn't count, nor does an argument error from a function that passes on `*args` or `**kwargs`, which llmproof fills only from your tests' calls or their type hints. Nor does an error somebody wrote that the function raises: its docstring or a comment in it says so (`Raises: KeyError: if it isn't sold`), a test of yours expects it, your code catches it where it calls the function, an `assert` asks it of the caller, or Python's own protocols do (`__getitem__`, `pop`, division). A note names those. A new file no machine can load counts too, and so does a new function none can run: it imports a name your own module doesn't have, a module your package doesn't have, or an undeclared package, or it uses a name nothing defines. | Makes the call, or imports the module. It fails on your code. |
| **Returns a type it does not declare** | A new function is annotated `-> int` but returns `None`, or returns a `list[str]` that holds an `int`. | Checks the type of the result. It fails on your code. |
| **Your new test can't fail** | A test the change added passes on the old code too, so it cannot catch the change it was written for, and no other new test that runs the function fails there. | A test that can. It pins the new behaviour, so it passes on your code and fails on the base commit. |
| **Your tests miss a bug** | llmproof planted a small bug in a changed line, and your tests still passed. Examples: a moved boundary, a flipped condition, a swapped operator, a deleted table entry. | Passes on your code and fails with the bug. Add it to your tests. |
| **No test covers this change** | No test runs the changed line at all. | A test that catches a bug in that line. |

## How it works

1. **Read the diff, and the intent.** llmproof finds the functions your change touched, including any that use a module-level constant you changed, the methods that read a class attribute you changed, properties and `__new__`. What stands around a function's body belongs to it: its decorators, the bases of its class, and the members of an enum or the default of a field that it uses. It skips edits that only touch docstrings or comments. A new file with no function in it only has to load. A change it can call nothing of, such as a constant another module reads, a lambda without a name, a nested class, a deleted or renamed module, or a file that no longer parses, is checked by your tests alone, on both versions, and by importing the module, if another file of yours does or if it only defines things as it loads. So is a changed file that isn't code, when your Python uses it: by its name (`rates.json`), by its folder and its kind (`'queries'` and `*.sql`), or through a template that extends it. llmproof also reads the files your change didn't touch, for code that uses a name it removed or calls a function in a way its new version doesn't take. It runs up to 12 of those functions and modules like changed ones, heading for the line that uses it, and names in a note those it can't run, such as a script no other file imports, which importing would run. The intent comes from `--intent`, the commit messages, the pull request text, or, in Claude Code, the task the agent was given.
2. **Call each function a few hundred times.** First comes a typical call, then the calls your own tests make, then edge cases, then seeded random inputs.
   - Calls in your tests with literal arguments, such as `bulk_price(2.0, 20)`, are reused, as long as each value fits the type hints.
   - The edge cases include the code's own constants and their neighbours: `quantity >= 10` gets 9, 10 and 11.
   - In a fifth of the inputs, the arguments' values know one another, as a caller's do: the name looked up is a key of the table beside it, the prefix begins the text, the place is the list's last, one table is the other but for an item.
   - Numbers and quoted values in the intent are tried too: "like 20 for 20%" adds 20.
   - A parameter with no type hint, or one that says only `dict`, `list` or `Any`, takes its shape from what the code does with it. llmproof first calls each version with stand-ins that note what the code reads, adds, loops over and compares: `order["lines"]` is a list of dicts that have a `price` and a `qty`, `event["body"]` a text with JSON in it, `account` an object of your class that has a `balance` and a `limit`. The inputs hold what the old version reads, as that is what your callers give. A note names what only the new version reads; it counts as a break only where nothing of yours names it and the change reads it in place of something else.
   - A call that runs past its time limit (`--timeout`, 2 seconds) is stopped, and its input is left out. The inputs that hold a number as big, or a list as long, then come last, and after a second such call they are left out: a function that loops over a number you hand it (`for day in range(days)`) costs seconds, not a minute. A note says on how many of its inputs a function was tried.
   - Inputs are built from the type hints. That covers numbers, strings, containers, `Optional` and unions, enums, dataclasses, `Decimal`, dates and paths, plus any class llmproof can build from its constructor.
3. **Replay the same inputs on the old version.** It runs where the new one does, in your project's folder, and finds each file the change touched as the base commit has it, byte for byte. Every other file it finds as it is now: your data, and what your package builds.
   - Any difference in behaviour is a behaviour change. If the intent names the function, the change was asked for: llmproof lists it, but doesn't count it. The same goes for a change that shows only on inputs using a value the intent names: "Add converter 3.19" asks for a change to `tpc('3.19')`. It goes, too, for a change in a function that a function the intent names calls, directly or through one other function: an issue about `hstack` asks for the fix in `row_join`, which `hstack` calls. The report says which function it came through.
   - If a changed module no longer imports but its old version does, that is a behaviour change too, whether a line of yours raised the error or Python's own library or a package did, for how your code uses it: a dataclass whose fields are in the wrong order, a regular expression that doesn't compile. So is an import that fails on a name the change deleted, even where the old version can't be imported (the report says the test ran on your code only). An error that may be about this machine (a missing library, no network, a package that can't load) is no proof, and a note gives it. If nothing imports, the check stops and says why, instead of reporting a clean result it never measured.
   - A class is tried in use. Most objects are filled by calls: `pop` on a new stack gives nothing, whatever a change did to it. So llmproof makes runs of calls on one object in both versions, `push(3)`, `push(0)`, `pop()`: about a thousand for a class that changed, with the changed method after others and before them, and with values that come back, as in `put('a', 3)` and `get('a')`. Properties and attributes are read, and `len()`, `in` and a loop are tried too. Each call in a run uses an input on which its method, alone on a fresh object, behaves as before. So a difference shows a change that lives in what the earlier calls left behind. The shortest run that shows it is the test: `obj.push(3)`, `obj.push(0)`, then `assert obj.pop() == 0`.
   - A function that does something else for the same input a second time, because of what the calls before it left behind (a default list that every call shares, a cache, a set or a counter outside the function), is compared call by call: both versions make the same calls in the same order, in processes of their own. The report shows the first call that does otherwise with the fewest calls before it that it takes: `added(3)` a second time.
   - A function that makes up an id, reads the clock or draws at random gives something else on each call. llmproof calls each version again with the same inputs, puts aside the places at which like calls differ, and compares the rest. Of such a place itself it compares what every call has alike: its type, its length, what it looks like. So the test holds on every call: `assert order('hello', 3)['count'] == 3` beside a new id, `assert len(code(6)) == 6` for a code drawn at random. A note names those places. A function that gives nothing but chance is skipped, with a note.
   - An input that reaches for another machine, which llmproof doesn't let your code do, is left out: what the code does there depends on the other machine's answer. A note names the machine and says how many inputs reached for it.
   - What your code asks for and this machine lacks is no fault of the change: a package, a file your project doesn't have, an environment variable that isn't set, an answer at the keyboard, a database's tables. A result that came of one is compared only where both versions asked for the same thing. So a new read of a file that only your server has proves nothing, and an `except FileNotFoundError` dropped around an old one is still proven. A note names what was missing. A file or a module the change should have brought with it still counts against it. To see whether a result rests on a variable that isn't set, llmproof calls again with a made-up number in its place.
   - No program your code asks for starts: calling `deploy()` a few hundred times must push, delete and shut down nothing. Each ends at once, as if it had done what it was asked, and llmproof compares the commands: `git push --force` where it was `git push` is a behaviour change, and `python -m pip` for `pip` isn't. What a program would have said, or written, isn't known, so a result that rests on it isn't compared, and a question put another way (`docker container ls` for `docker ps`) is named in a note. A program that only looks does start, if it is installed: `git log`, `node --version`. A finding's test gets the commands as `programs` (`assert programs == ['git push origin main']`), and starts none either.
   - Nor does a call reach what runs on your machine already. Deleting a made-up id must take no row from your development database, send no mail through Outlook and press no key. A connection to this machine is refused, as if nothing listened there, whether your code makes it through a socket or through a database driver written in C (psycopg2, mysqlclient, pyodbc, oracledb and others). A server that the call itself starts does answer. Other applications (COM), the screen, the camera, the clipboard, serial ports and your password store aren't there for it either, and what would click, type or play a sound is noted and compared as a command is: `pyautogui.click(10, 20)`. A result that came of one of these is compared only where both versions asked for the same thing. Your own tests reach your machine as before.
   - Things go wrong in ordinary use, and a rewrite often drops the code that copes. When both versions of a changed function read, list, remove or ask about a file or a folder of your project's, llmproof also calls them without it. When they load JSON, write a file, make a folder or ask a server, it makes that fail in both versions, as the real call fails: malformed JSON, a file that can't be written, a server that can't be reached. When they ask for a program, it has that fail, and then not be installed. If the versions cope differently, on an input where they otherwise agree or both reach for another machine, the rewrite changed the error handling, often by dropping a `try/except` or an `exists()`. One that copes as before by other means is no change: `Path.read_text` for `open`, `check_output` for `run`, `httpx` for `requests`. Nor is a check the change adds, such as `check=True` where the old code never looked whether the program had failed: a note names it. The test moves the file aside while it runs, or makes the same call fail with `unittest.mock.patch`.
   - A call that leaves an argument out gets each version's own default. So `timeout=10` turned into `timeout=30` is a behaviour change where the function then does something else, and a default moved into the code is none. An object of your class that is made without one of its fields gets each version's own, too.
   - A parameter that got another name is known by its place, its type hint and its use, and two that changed places are passed by name. A note says which calls worked before and raise `TypeError` now: one that names `n`, which is `count` now, or one that leaves out what has lost its default.
   - Of an object of yours, in what a function gives or leaves in its arguments, what counts is what code that reads it finds there: its class, and what it holds under each name it had. An attribute that the change adds is no change of behaviour, and one that a property replaces counts by what it gives. What it keeps to itself, under a name that starts with `_` or says that it is a cache, counts by what calls show: llmproof calls the methods of these very objects on both versions, `price(3).tax()`, and a balance kept in cents is no change while each answer is as it was. The test asserts the places that differ: `assert lines([3])[0].price == 6`.
   - Of an error, what counts is what the code that catches it finds there: its class, and what it holds, such as a `status`, a `code` or the name of a field. The test asserts what changed: `assert caught.value.status == 404`. Its message is for people, and so is any text in it with a space: other words are no change.
   - What a function tells the objects it is handed counts too, as that is often all it does: the mail it gives to `mailer.send`, the statement and the values it gives to `db.execute`, `db.commit()`, the lines it writes to `out`. An object that your code only calls is made of mocks that record each call. The same said in other words is no change: an argument passed by its name, an SQL statement laid out otherwise. A call in the place of another (`executemany` for a loop of `execute`), and one that only the change makes, are named in a note.
   - What a function prints counts where printing is all it does, as in a report or a program's `main`: `assert capsys.readouterr().out == 'Total: 1.00\n'`. A line that a function prints on its way to something else is for whoever watches it run: a note says how it changed.
   - What a function leaves in files counts: `assert json.loads(Path('scores.json').read_text(encoding="utf-8")) == {'count': 2}`, or that `cache.json` is gone. JSON is compared by its values, a table by its cells, other text as it reads, a link by where it leads, and the rest byte for byte. A file that only the change writes, beside what it wrote before, is named in a note. A log is left out, and so is what a call writes to the temporary folder.
   - An `async` function is awaited, an async generator is read to its end, and the test does the same: `assert asyncio.run(total([5, 2], 1)) == 6`.
   - New functions are checked for crashes, and for return values that break their own annotations.
   - A crash where the old version returned counts even where the intent names the function: a task that asks for a change rarely means a crash. The input must be one llmproof didn't guess: a call your tests made, or values of the types the parameters declare, default to, or are used as.
   - A method that now overrides an inherited one, such as an `__eq__` of its own, is compared with the one the class inherited before.
   - On the first 50 inputs, each function is also checked for the laws it may keep: applied again to its own result, it changes nothing more; a function beside it, found by name (`dumps` and `loads`, `encode` and `decode`, `to_dict` and `from_dict`, `rgb_to_hex` and `hex_to_rgb`), undoes it; two objects built alike are equal and hash alike, and two that compare equal hash alike; the order of its first two arguments makes no difference; it leaves the arguments it is handed as they were. A law the old version kept on every input it applied to (at least 5, and at least 2 where the function changed something), and the new version breaks, is a finding of its own, even where the intent asks for the change: a task asks for new results, and rarely for a phone number that gets a second country code when it is normalized again. Only an intent that asks for a change made in place sets aside the last law.
   - A comparison such as `__eq__` or `__lt__`, whose other argument has no type hint, is given another object of its class: first the same one, and near copies of it, with its text in another case or with spaces around it.
4. **Check your new tests against the old code.** Every test function the change added or edited runs against the old version of the source, while the new tests themselves are kept.
   - A test that passes on both versions proves nothing about the change, so llmproof writes one that does.
   - Names that are new in the change get stand-ins that fail when called. A test module that imports a new function can still be judged test by test.
5. **Plant bugs in the changed lines, and run your tests against each one.** Only the tests that reach the changed line run, several bugs at a time, and results are cached, so this stays fast.
   - For each bug your tests miss, llmproof looks for an input where the bug changes the result.
   - It picks tests greedily, so one test catches as many planted bugs as it can.
   - A bug that changes nothing is probably harmless, and is not reported.
6. **Shrink, locate, write, and run every test twice.**
   - Each breaking input is made as short and as plain as llmproof can while it still breaks, and still matches the type hints: `score({'a': {'b': 0}}, 'a', 'b')`, not `score({'d': {'\n': 266, 'odrwn': 5}}, 'd', '\n')`.
   - llmproof traces which changed line the input runs: that is the suspect line.
   - Each test is written, then run twice in fresh processes, and against the old code or the bug where that matters. A finding is reported only if its test does exactly what the report says, every time.

### Rules it never breaks

- **The expected value in every test comes from running real code.** It comes from the old version, your current code, or the crash itself, never from a model's guess. So a finding can't be a wrong test that fails for the wrong reason. Task checks and task examples, which you turn on, are the exceptions: each is reported under its own heading. Task checks count only with `--count-task-checks`, and task examples never count.
- **It never edits your files.** Python's own import machinery loads planted bugs and the old version from temporary files. The only thing llmproof writes into your project is `.llmproof/`.
- **Nor does the Python, JavaScript or TypeScript it calls.** llmproof may call your `add_todo` or `delete_all` hundreds of times, on made-up values. Each call finds your real files where they are, by any path. What it writes, renames or deletes, a SQLite database's rows included, it does in copies, and the next call starts from your files again. When you run a proof by hand, your files end as they were too.
- **Your secrets stay out of reach.** The code under test runs without tokens, keys, passwords, cloud credentials or `GITHUB_*` variables in its environment. The Python, JavaScript and TypeScript that llmproof calls find no `.env` file, private key or other file that a name like those marks as secret, unless git keeps it.
- **No flaky findings.** Every input is called twice, which catches randomness, the clock and shared state, and every test is run twice before it is reported.
- **No leftovers between calls.** What one call writes, no other call or run sees, so a file it leaves behind can't pass for a change in behaviour.
- **It needs no dependencies, no API key and no network.** The harness runs in your project's own Python, or its own Node. Only `--task-checks` calls a model, through the agent you name, with that agent's own sign-in.

## Use it

```text
llmproof check                          # your uncommitted changes, against HEAD
llmproof check --base origin/main       # a branch, against where it left main
llmproof check --intent "what you meant to change"
llmproof check --no-mutants             # faster: no planted bugs; your tests run once, for any the change breaks
llmproof check --json                   # a fix packet per finding, for agents and tools
llmproof review --markdown              # the same check, advisory, as a pull-request comment
```

- **What it compares:** with no `--base`, uncommitted Python changes are compared with `HEAD`, and a clean branch with the point where it left `main`.
- **`--strict`:** count every behaviour change, even ones the intent names or that only end a crash.
- **`--keep-env NAME`:** let one secret-looking environment variable through to your tests. Repeat it for more.
- **`--isolate`:** run your code in the system's own sandbox. It gets no network at all, not even this machine's other programs; it writes only in llmproof's temporary folder; and it has an empty home folder of its own, so your SSH keys and cloud credentials are out of its reach. It reads the system's folders, your project, and the Python, Node or Go it runs on. Linux uses bubblewrap, the sandbox Flatpak uses (`sudo apt install bubblewrap`). Windows uses an AppContainer, Windows' own sandbox for apps: the first time, llmproof lets it read your project and its Python by adding one entry to their permissions, and `llmproof clean` takes those back. A test that needs the network, or a file in your home folder, fails the same way on both versions. Not on macOS yet.
- **Which Python runs your tests:** the active virtualenv, else `./.venv`, else the one running llmproof. `--python` picks another.
- **Exit codes for `check`:** `0` HELD, `1` PROVEN, `2` STOPPED, `130` stopped with Ctrl+C. `review` exits `0` unless it was stopped, so it comments on a pull request without failing it.
- **The fix packet:** each finding in `--json` carries the input, the expected and actual results, the suspect line, and the test's file, name, source and command.
- **`--deep`:** CrossHair searches for the inputs that reach each path of the changed functions, such as the one `if n * 7 + 3 == 700003` waits for, which random inputs never hit. It needs `pip install "llmproof[deep]"` where your tests run. CrossHair only proposes inputs: llmproof runs each one on both versions, as usual.
- **`--search SECONDS`:** for each changed function, how long to search for inputs that run the changed lines its first inputs missed (default 5; `0`: no search). Like a coverage-guided fuzzer, it nudges inputs that ran the function, often towards the numbers and texts the code compares with, and keeps a nudge that runs a changed line once a second call gives the same result. Both versions run on each one it keeps, as on any other input. It gives up after 150 nudges in a row that run no new line.
- **`--test-calls N`:** of the calls your tests make to each changed function, how many different ones llmproof records as the tests run and runs as inputs of its own, on both versions (default 30; `0`: none). They are as real as your tests: a coupon your code makes at run time, an object a fixture builds. So they reach lines that made-up inputs and the search never do, and the search starts from them for the lines still missed. A call is recorded when each of its arguments can be written down and rebuilt equal: plain values, dataclasses, objects whose pickling is a call, as sympy's are, and objects pickle makes again from their attributes, such as a cart a test filled item by item. A proof from one shows the call with the test's values; an object made from its attributes appears as `_restored(Cart, {'items': [10, 20], 'owner': 'staff-ada'})`, with that short helper in the proof's file. `stats.unwritten` counts, by argument type, the calls left out.
- **`--related-tests N`:** when only some of your tests run (`--tests`, or the test files that import the changed modules when your whole suite is too slow), how many of your other test files llmproof also runs, for tests your change breaks there (default 25; `0`: none). The likeliest first: up to two that read your Python files (a code-quality test such as sympy's `test_code_quality.py`), then a file that imports a changed module, one that names a changed function, a function that calls a changed helper (`stack`, for `_stack_once`) or a setting the intent names (`rst_prolog`), one with a test named for the changed function (`test_gettext_glossary_terms`, for `make_glossary_term`), one named for a module that imports a changed one (`test_dataset.py`, when `dataset.py` imports the changed `merge.py`), one beside the changed file or in a tests folder above it. They run a few to a process, as many processes at once as `--jobs` allows, before llmproof plants bugs, for twice the time your chosen tests took (a minute at least, one `--suite-timeout` at most) and half the `--budget` left. A test that fails there, and passes on the base commit, is a finding like any test of yours the change breaks, and says which file it was found in. A test that reads your files is run on the base commit in a copy of it, as the files on disk are the new ones, and counts only when its failure names a file the change made. `stats.related` counts the files, `stats.related_files` names them, and `stats.related_unrun` names those chosen whose tests didn't run.
- **`--min-score PERCENT`:** fail when your tests catch fewer than that share of the planted bugs that change a result: a mutation-score gate on the changed lines. It fails even `review`.
- **`--max-findings N`:** how many findings one run proves in each language (default 20). When a change has more, a note names the functions they are in. In Python the next run on the same code goes on with those; for JavaScript, TypeScript and Go, raise the number.
- **`--budget SECONDS`:** stop searching after that long, or once there are `--max-findings` proofs, and report what was found and what was left unchecked.
- **`--jobs N`:** how many of your tests' processes run at once: planted bugs, the runs that confirm each proof, and your other test files (default: half your CPU cores, at most 4).
- **Big branches:** one run checks up to `--max-functions` changed functions (default 40). The next run on the same code picks up where it stopped, and lists everything found so far, so does a run that `--budget` cut short, or one that had more findings than `--max-findings`. The progress lives in `.llmproof/session.sqlite`. Change the code and a new session starts; `--fresh` starts one anyway.
- **Past findings first:** llmproof keeps each finding with the input that broke the code. Every later run tries those inputs first, so a bug found once is found again however the other inputs change, and `llmproof replay` runs their tests again.
- **Your team's bugs:** list the bugs you know to look for in `pyproject.toml`, and llmproof plants each one wherever `find` appears on a changed line, ahead of its own (Python 3.11 or later reads them):

  ```toml
  [[tool.llmproof.operators]]
  find = "timezone.utc"
  replace = "None"
  why = "a naive datetime"
  ```

More commands:

```text
llmproof watch              # check again every time you save (planted bugs and your tests off, so it takes seconds)
llmproof keep               # move the proofs that pass on your code into tests/llmproof
llmproof replay             # run earlier findings' tests again: which bugs are still there
llmproof browse             # page through the last check's findings: read a test, run it
llmproof badge              # Markdown for a "proof-checked" badge (--stats adds what it caught)
llmproof stats              # "llmproof caught 11 bugs in the last 7 days; 9 of them are fixed."
llmproof clean              # remove temporary folders that killed runs left (each check removes a few itself)
                            # and, on Windows, take back what --isolate let its sandbox read
```

Add `.llmproof/` to your `.gitignore`. It holds the findings, a cache of planted-bug results, the session a big branch is checked in, and the history behind `stats`. llmproof never reads a cache or session that git tracks, since a commit could plant results in it. Mark a line `# pragma: no mutate` to keep planted bugs off it.

### Task checks: tests from the task, by your own agent (optional)

Most wrong patches are wrong in a way only the task defines: the code does something, the same way every time, but not what the issue asked. llmproof's proofs can't see that, because their expected values come from running code. `--task-checks` asks your coding agent for a second opinion that can, and keeps it apart from the proofs:

```text
llmproof check --task-checks claude --intent "total adds 10% tax to the sum of the prices"
```

1. **Your agent writes checks without seeing the change.** llmproof sends it, on standard input, the intent and the old code of each changed function (only the signature, for a new function), and asks for pytest checks of what the task says. `claude` runs as `claude -p` with no tools, no MCP servers, no slash commands and no settings files, so your hooks don't load and nothing is saved to its sessions. Any other command that reads a prompt on standard input and prints its answer works too: give it in quotes.
2. **Each file is read before any of it runs.** A check may import only the changed modules' functions and classes, a few things from pytest (`raises`, `approx`, `warns`, `mark.parametrize`, `param`) and standard modules that reach no files, processes or network, such as `math`, `decimal`, `json` and `re`. It may not use `open`, an attribute that starts with `_` or a name that starts with `__`, set or delete an attribute, use a module it imports whole other than as `module.name`, or run code of yours while the file loads. One broken rule and none of the file runs. In the file llmproof writes, each builtin a check may not use refuses until the check binds that name itself, so no trick of scope reaches the real one. As a check runs, each attribute it reads and each name it imports is checked for what it turns out to be: a check can't reach a module other than those it may import, or a builtin it may not use, even through a class of yours that keeps `sys`. A check that tries is blocked. A check that imports a name your code doesn't define is set aside, and the rest still run. Each check gets a file of its own, with only the imports it uses, so a check of a function the change adds, which can't load on the old code, costs no other check its result.
3. **A guard is on from the moment the first check's file loads until the run ends.** It refuses to start a process, signal one, load native code or use the network. It also refuses to write a file outside the run's temporary folder, or to read one outside your project, Python's own folders and that temporary folder. Inside the project, `.git` and `.env` files stay closed too. What your code writes in your project goes to a copy, as in every call llmproof makes, so a check of code that saves a file can run. What a check does while its file loads is guarded, and so is anything it leaves behind for pytest to call once the test is over. Your modules are imported just before the guard goes on, as your own tests import them, so what your code does as it starts is not held against a check. A check that tries any of these is reported as blocked.
4. **Each check runs twice on your code and twice on the old code,** and lands in one place:
   - **fails on your change:** the task says one thing and your code does another, the same way twice. The report shows the assertion, and whether the check passed on the old code. A check that doesn't finish in 45 seconds on your code, twice, where it finished on the old code, fails too: the change hangs. A hang costs only that check its result.
   - **confirms the task:** it fails on the old code and passes on yours.
   - **doesn't fit your code:** it calls a function, or passes an argument, that your code doesn't have.
   - **blocked:** it tried something a check may not do.
   - **left out:** it passes on both versions, or didn't do the same thing twice.

A check that fails on your change is not proof on its own, since a model's reading of a task can be wrong. So it doesn't change the verdict unless you add `--count-task-checks`. The checks are kept in `.llmproof/task-checks/` to read and run. The agent's answer is kept in `.llmproof/task-checks-cache/`, so the same task on the same old code doesn't ask it again (unless git tracks that folder, or you add `--fresh`). `--task-checks-timeout SECONDS` (default 300) is how long the agent has to answer. llmproof itself still needs no API key: the agent runs as you, with its own sign-in.

### Task examples: the outputs the task shows (optional)

Issues and pull requests often show what code should do as a Python session. `--task-examples` runs that session on both versions and compares what each line gives with what the task shows. It needs no model and no agent:

```text
llmproof check --task-examples --intent "$(cat issue.md)"
```

1. **The example is read from the intent.** Each `>>>` line, with its `...` lines, is one step, and so is each IPython `In [1]:` line. The lines under it, up to a blank line or the next prompt, are the output the task shows. Code fences, IPython's `%` and `!` lines and lines marked `# doctest: +SKIP` are skipped, and so is a line that isn't Python 3, such as Python 2's `print x`: the rest still runs. A pull request's text is read as it was written, without its folded release notes.
2. **It is read before any of it runs.** A step may import from your project's packages, numpy, pandas, scipy, sympy, mpmath and the standard modules a task check may use, and `from your_package import *` is fine. Otherwise it follows the task checks' rules, and may not define a class, use a decorator, or catch an exception under a builtin's name, which Python unbinds when the except block ends. One broken rule and none of it runs.
3. **It runs as Python's prompt runs it,** as one session, with the guard task checks have. As it runs, each attribute a step reads and each name it imports is checked too, since the text can't say what they are: a step can't reach a module other than those it may import, or a builtin it may not use, even through a module of yours that imports `sys` (`your_module.sys`). A step that tries is blocked, and of what `from your_package import *` binds, such a name is left out. Each step shows what it prints and the value of each expression, or the last line of the error it raises. The session runs twice on your code and twice on the old code.
4. **Each line the task shows an output for lands in one place:**
   - **gives what the intent shows:** the old code gave something else, and yours gives what the task shows.
   - **still gives what it gave:** the task shows another output, and yours gives what the old code gave.
   - **gives something else:** your code changed the output, but not to what the task shows.
   - **shows what the old code gives:** often the problem the task describes, or something that stays.

Outputs are compared with their spacing folded, and an error by its last line, without the module before its name. An output with an address in memory (`0x7f...`) or one cut short with `...` isn't compared. A line isn't judged when it gives a different output on a second run, or names something neither version has. When nothing in the example gives a different output on your code, though it shows an output the old code doesn't give, the report says the change may not do what the task asks. Task examples never change the verdict, since an example can show what another version gave. The example is kept in `.llmproof/task-examples/` as llmproof ran it.

### In Claude Code

One command sets up the project:

```text
llmproof install claude
```

It adds llmproof's MCP server to `.mcp.json` and the Stop hook to `.claude/settings.json`, and leaves your other settings as they are. You can also install the Claude Code plugin, which bundles the hook, the server and a "proof gate" skill:

```text
/plugin marketplace add DeChuks-hub/llmproof
/plugin install llmproof@llmproof
```

When the agent tries to finish, the hook checks the change, reading the task from the session as the intent, and hands any findings back to the agent to fix. If the same findings remain after a retry, the hook lets the agent stop. So does a third retry in a row with new findings. That way a bug the agent can't fix never traps it in a loop. The hook never keeps the agent waiting more than 10 seconds (`llmproof hook --budget SECONDS`). The check runs in a process of its own, and when it needs longer, the agent stops while the check goes on. Proof it finds then wakes the agent through the hook's second entry, `llmproof hook --wake`, which Claude Code runs in the background (`asyncRewake`). Without that entry, the proof reaches the agent the next time it stops on the same code. A check that a newer stop replaces gives way to it. `LLMPROOF_HOOK=off` in the environment, or under `env` in Claude Code's settings, switches both entries off. When the agent finishes, you see the session's score: "llmproof caught 3 bugs in this session; the agent fixed all 3."

To run the agent's code in the system's sandbox every time, add `--isolate` to the hook's command (`llmproof hook --isolate`: the check it leaves running in the background goes in the sandbox too) and to the server's (`llmproof mcp --isolate`). An agent can ask the server for the sandbox on any check; it can never turn off one the server was started with.

### With other agents

```text
llmproof install cursor     # or: vscode, copilot, gemini, aider, codex
```

- **Cursor, VS Code Copilot and Gemini CLI:** each gets the MCP server in its own settings file.
- **aider:** gets llmproof as its test command, so it fixes what llmproof proves after every change.
- **Codex:** keeps one settings file for all your projects, so llmproof prints the lines to add rather than editing it.
- **Any agent:** `--dry-run` shows what would change first, and `llmproof uninstall <agent>` takes llmproof out again.

### In VS Code

The extension in [`vscode/`](vscode/README.md) runs `llmproof check` from the command palette (**llmproof: Check this change**). Each finding becomes a problem at the line its breaking input runs, with a quick fix that opens the test proving it. The status bar shows the verdict. It works only in a workspace you trust, and only your own settings choose the program it runs and its options; a workspace can only name the base to compare with (`llmproof.base`). It isn't on the Marketplace yet: build it with `npm test` in `vscode/`.

### In CI

The GitHub Action comments on each pull request with llmproof's findings. Each finding comes with its test, folded underneath. It uses two workflows, so the code from a pull request never runs next to a token that can write:

- [`examples/workflows/llmproof.yml`](examples/workflows/llmproof.yml) **checks the pull request.**
  - It runs the pull request's code, so its token is read-only and isn't left in `.git/config`.
  - llmproof also hides `GITHUB_*` variables from that code.
  - It uploads `report.json` as an artifact.
- [`examples/workflows/llmproof-comment.yml`](examples/workflows/llmproof-comment.yml) **posts the comment.**
  - It can write comments, so it never checks out or runs the pull request.
  - It asks GitHub for the pull request's number, never the artifact.
  - It renders the comment from the JSON with llmproof itself, so the pull request can't choose the comment's text.

```yaml
- uses: DeChuks-hub/llmproof@v0          # after setting up Python and your dependencies
  with:
    fail-on-proof: "false"               # "true" blocks the merge instead of commenting
```

The commit messages and the pull-request text are read as the intent. Without the Action, `llmproof check --base origin/main` fails the job when it has proof.

**Code scanning.** `--sarif-out FILE` writes the findings as SARIF, each at its suspect line with its input and the command that runs its proof. In the comment workflow, `sarif: "true"` uploads them to code scanning (it needs `security-events: write`); `llmproof render report.json --sarif` does the same from a saved result.

## Benchmarks

`benchmarks/` measures llmproof on patches whose correctness is known:
- how many buggy patches it proves wrong;
- how many false alarms it raises on correct ones;
- how long each patch takes.

An offline sample runs anywhere:

```text
python benchmarks/sample/make_sample.py
python benchmarks/bench.py benchmarks/sample/build/cases.jsonl
```

On that sample (three patches that all pass their tests) llmproof proves both buggy patches wrong and raises no false alarm on the correct refactor. Three patches show the harness works. They say nothing about catch rates on real projects. See [benchmarks/README.md](benchmarks/README.md) for running it on published sets of plausible-but-wrong patches.

llmproof has also been run on 20 real repositories, each at a commit an AI tool wrote: Claude, Copilot's coding agent, Cursor's agent and Devin. The runs were on GitHub's throwaway machines, with no token and no secrets. At 0.2.0's code (22 December 2026), 19 of them could still be checked: one repository has been deleted. In the AI-changed lines, the projects' own tests caught 39 of the 172 bugs llmproof planted. llmproof proved 7 behaviour changes, and found 19 changes no test covers and 3 planted bugs the tests miss. The behaviour changes are in six repositories: the four where October's run found changes their commits made on purpose, and strix and super-dev, where each is what its commit was for, though the commit message doesn't name the function. October's run also turned up four false alarms in llmproof, all fixed since. The full table is in [benchmarks/README.md](benchmarks/README.md#results-22-december-2026), and what each repository taught llmproof is in [October's results](benchmarks/README.md#results-29-october-2026).

**SWE-bench.** llmproof also ran on 30 SWE-bench Verified patches that pass the official tests but that PatchDiff (2025) found wrong, each next to its accepted fix, in SWE-bench's own containers, with the issue as the intent. 27 ran. These figures are from 22 December 2026, after 0.2.0 (commit `3c816ac`), with each accepted fix run with the test changes its pull request made.

| | 27 wrong patches | their 27 accepted fixes |
|---|---|---|
| Flags: proof that the change does something wrong (a behaviour change, a crash, a test of yours it breaks) | 21 | 0 |
| Notes: a gap in the tests (a changed line no test runs, or a planted bug they miss), each with a test that closes it | 1 | 1 |

The notes are counted apart from the flags because they say something true about a project's tests whichever patch is right, so they are shown here rather than hidden or added to the flags.
- **21 wrong patches break a test the project already had.** Each such test passes on the base commit and fails on the patch, twice each way in fresh processes. llmproof is handed only the test files SWE-bench runs, those the task's tests are in, and also runs up to 25 of the project's other test files, the likeliest to use the changed code first (`--related-tests`). For 20 of the 21, a test it found is in one of those, and none further down the list than the eleventh.
- **For 18 of the 21, a test llmproof found is one PatchDiff found the patch fails and the accepted fix passes:** all five of sphinx-7440's, of sphinx-8120's and of sympy-22456's, all eight of scikit-learn-25102's (LearnByInteract), and both sympy-15017 patches' `test_TensExpr`. 17 of those 18 are in files SWE-bench doesn't run. The other three (sympy-13757, sympy-19346 and sympy-20801, LearnByInteract) break sympy's `test_code_quality.py::test_files`, which checks the project's files for style: a test the project runs, though not one PatchDiff names.
- **5 of the 21 also change behaviour the issue doesn't ask about,** each proven with a test llmproof wrote. sphinx-8593: `extract_metadata(':meta ')` returned `{}` and now returns `{'': ''}`. sympy-15017, two agents: both patches change the mutable array, which the accepted fix leaves alone. Both also break sympy's `test_ndim_array_initiation`, which asserts that a rank-0 array has length 0, where the issue asks for 1: the accepted fix updated that test, and neither patch does.
- **No flags on the accepted fixes.** On each fix, the same search found no test it breaks.

Most of the other wrong patches are wrong in the way the issue defines, and llmproof's proofs can't know what the issue expects: they prove what changed, what breaks and what is untested. [Task checks](#task-checks-tests-from-the-task-by-your-own-agent-optional) and [task examples](#task-examples-the-outputs-the-task-shows-optional) are for that, and aren't in these figures.

On the same patches, with the same tests and time, mutmut flagged 21 of the 27 wrong patches and 11 of the 27 fixes: its surviving planted bugs say the tests are weak, right patch or wrong. CrossHair flagged 3 and 3, on sympy-13031's and sympy-22714's patches and fixes alike, and on two inputs the code never gets. Details, and how to run all three, are in [benchmarks/README.md](benchmarks/README.md#swe-bench-patches-that-pass-the-official-tests-but-are-wrong).

## How it differs from other tools

- **AI review bots** read the diff and leave opinions. You still have to work out which ones are true.
- **AI test generators** write tests that pass on your current code. If that code has a bug, the tests lock it in.
- **Mutation testers** score your whole suite and list the bugs that survive it. Then you write the tests yourself, and filter out the survivors that change nothing.
- **LLM edge-case runners** run tests that a model wrote. Each verdict is only as right as the model's idea of the expected value.

llmproof looks only at what you changed. Its expected values come from running code. For every bug your tests miss, and for every new test that can't fail, it gives you the test that catches it. When you want a model's reading of the task as well, [task checks](#task-checks-tests-from-the-task-by-your-own-agent-optional) run its tests on both versions, behind an allowlist and a guard, and keep them out of the verdict unless you say so. When the task shows its own example, [task examples](#task-examples-the-outputs-the-task-shows-optional) run it on both versions, with no model at all.

## Languages

JavaScript, TypeScript and Go left preview on 22 December 2026, by the rule set for them in November: a run on real projects showed each with no false alarm. That run checked ten AI-written commits in public JavaScript and TypeScript projects and ten in Go projects, and found 1 real behaviour change ([the results](benchmarks/README.md#results-22-december-2026)). Python goes furthest, as the table shows.

| | Python | JavaScript and TypeScript | Go |
|---|---|---|---|
| Runs in | your project's Python | your project's Node, 22.18 or later (it runs TypeScript as-is; your project's own compiler reads what it can't, such as JSX) | your Go toolchain, offline |
| Behaviour changed (old against new) | yes | yes: exported functions, classes, methods and static methods, and what they change in their arguments and tell their callbacks; ES modules and CommonJS | yes: functions whose parameters are built-in types, and slices and string-keyed maps of them |
| Your change breaks one of your tests | yes | not yet | not yet |
| Breaks a caller it didn't update | yes | not yet | not needed: the compiler checks it |
| Crashes on a valid input | yes, by type hints | yes, for functions whose parameters have TypeScript types, those your files and packages declare included, or JSDoc `@param` types | yes: a runtime panic in a new function (index out of range, nil map, division by zero) |
| Returns a type it does not declare | yes | not yet | not needed: the compiler checks it |
| Your new test can't fail | yes | not yet | not yet |
| Your tests miss a bug (planted bugs) | yes | not yet: next | not yet |
| The test it writes | a pytest file | a `node:test` file, which needs no test framework | a `_test.go` file |

For JavaScript and TypeScript, llmproof calls what a file exports.

- **Changes beside it.** A change to anything else in the file (a constant, an import, a class's field, a function the file keeps to itself) is checked through the exported functions of that file that use it, and the finding names what they use.
- **What a call does** is more than what it returns or throws: it's also what becomes of what it is handed. llmproof compares the object, array or `Map` that a call changes, the object whose method it is, what a callback is called with, and what a generator gives (its first 200 items: a test of one that never ends reads only as many as show the difference). Of an object of a class, what counts is what code that reads it finds there: its class, its fields and its getters. A field that the change adds, one whose name starts with `_`, and one more argument for a callback are no change of behaviour. The test reads the places that differ: `assert.deepStrictEqual(cart.total, 3)`.
- **What an error holds** counts as its class does: a `status`, a `code`, the fields of an object that is thrown. The test expects them: `{ name: "ApiError", status: 404 }`. Its message is for people, so other words are no change.
- **Inputs** come from your types, the numbers, texts and lengths the code compares against, literal calls in your `*.test.*` and `*.spec.*` files, and values the intent names. Among them are the plain call, with only what must be given, and none, one and more arguments for a rest parameter. An interface, an alias, an enum or a generic is read where it is declared: in your files, or in the types of a package they import. Where llmproof can't read a type it guesses, and on a guess it only compares: it never says that a new function crashes. Nor does it on a call of your tests that the types don't allow. A function on which every input ended in an error of its own is named in a note, not counted as checked.
- **A finding shows a small input.** What makes no difference is taken out of an object or a list, as long as its type lets it, and the test holds what is left.
- **A finding's test** runs with `node --import ./.llmproof/findings/llmproof-resolve.mjs --test <file>`. The small hook file lets imports resolve the way your project writes them: `./price` or `./price.js` for `price.ts`, `./services` for `services/index.ts`, and `@/lib/price` for the file that the `paths` of your `tsconfig.json` or `jsconfig.json` say it is. A stylesheet, a picture, a font or a text your code imports is what a build makes of it: class names, an address, its text. The test imports `llmproof-guard.mjs`, beside it, before your code, so that it changes only copies of your files and starts nothing when you run it by hand.
- **What Node doesn't have.** llmproof stands in for a package only the program that runs your code provides, such as `vscode` in a VS Code extension: one your project has types for (`@types/vscode`) and no code. Each input that uses the stand-in is left out, and a function whose every input used it is named in a note, not counted as checked. A name your code's runtime provides and Node doesn't (`document` or `navigator.clipboard` in browser code, `__dirname` in TypeScript built to CommonJS) is left out the same way, never called a crash: in TypeScript any such name counts, since TypeScript accepts only declared names, and in JavaScript only the globals a browser, a worker, an extension or a host program provides, so a misspelt name is still proven to crash.
- **What llmproof keeps from your code.** An input that reaches for another machine is left out the same way: what the code does there depends on the other machine's answer. So is one that asks for a program, or for a service on this machine: in JavaScript no program starts, not even one that only looks, and the commands aren't compared yet.
- **A call that never ends** is stopped after a few seconds, and that input is left out. The function's other inputs, and the file's other functions, are checked as ever.
- **TypeScript and JSX.** Node runs TypeScript by removing its types. The TypeScript that removing types can't run (enums, parameter properties such as `constructor(private rate: number)`, namespaces that hold code) it runs transformed, with `--experimental-transform-types`: a check that meets some runs that way, says so in a note, and writes the flag into each finding's command. A type may be imported like a value (`import { Deferred }`, where `Deferred` is an interface), as tsc allows, and a `.ts` file written as a module runs as one in a package whose package.json says `"type": "commonjs"`. What Node can't run at all (JSX, a decorator, a type imported from a package like a value, `__dirname` or `require` in a file it reads as an ES module), your project's own compiler reads, as your build has it do: the `typescript` your project has installed (2 to 6; version 7 has no function that compiles one file), or `jiti` 2. That check, and its findings' tests, then run every file of yours compiled, and a note says so.
- **Not yet.** Changed React components and hooks are named in a note and not checked: llmproof can't render one. Where none of those compilers is installed, and for Vue and Svelte, each changed file is named in a note and in `stats.unrunnable`.

Files a tool built are left out, as their sources are what a change should be checked in. For JavaScript and TypeScript, that's anything under `dist/`, `build/`, `out/`, `coverage/` or `vendor/`, `.min.js` and `.d.ts` files, and any file that is minified (its lines average over 110 characters), compiled (it ends by naming its source map), or marked `@generated` or `DO NOT EDIT` in its first five lines. For Go, it's `vendor/` and `testdata/`, and the files Go's own rule calls generated: a `// Code generated … DO NOT EDIT.` line before the package clause. A check names each changed file it left out for what the file holds.

For Go, inputs come from the parameter types and from the numbers and strings the function uses. Methods, generic functions and functions with named parameter types are skipped, with a note. A finding's test lives in `.llmproof/findings` and joins its package only for the run: `go test -overlay .llmproof/findings/go-overlay.json -run '^TestBulkPriceChanged$' ./pricing`.

Java, C#, Rust and the rest are not supported yet; each needs its own harness and toolchain.

## Limits

- **Python, JavaScript, TypeScript and Go, and Python goes furthest.** See the table above for what each language gets.
- **Some functions are skipped,** with a note saying why. These are property setters, methods of nested classes, functions that need an open file or a value of a type llmproof can't make, and methods of classes llmproof can't build. A callback is given lambdas and mocks that record their calls, so the calls they show are only as varied as a lambda that returns its first argument or a fixed value, or a mock that returns one value or raises.
- **Intent is matched by name.** A behaviour change counts as asked for only when a sentence of the intent names its function, for example `apply_discount` or "apply discount", or names a function that calls it, or names a setting, written as code writes one (`rst_prolog`), that a function of yours hands it in a call (`prepend_prolog(content, self.config.rst_prolog)`), and doesn't say the behaviour stays the same. A name with dots before it (`io.fits.Card._format_float`) counts when every word before the name is a part of the function's module or class, case aside, so `os.path.join` names no `join` of yours. Calls are matched by name too, so a function that shares its name with a method of a built-in type, like `get` or `join`, is never reached through its callers. A call is read as it is written: a variable is never a call, a method is reached only as `x.name`, and through `self` or `cls` only from a class that can run it. Words like "refactor", "tidy up", "rename" or "speed up" say it should. `--strict` turns intent off.
- **Runs of calls on one object are compared between versions, but planted bugs are judged one call at a time.** A planted bug that shows only after other calls on the same object is not found yet.
- **Guessed types are handled carefully.** When a parameter has no type hint, one that says little (`dict`, `Any`) or one llmproof can't read, llmproof guesses from its default value, its name and, in Python, what the code does with it. On those inputs, behaviour is compared only where the old code accepted the input. A function that accepted none of them is named in a note, and isn't counted as checked.
- **A call that never ends proves nothing yet.** An input on which either version runs past its time limit is left out, also where only the new one does. A note says so where that leaves nothing to compare.
- **What an object is told is compared method by method.** That `commit()` now comes before `execute()` is not seen. An SQL statement is compared as it is written, but for its layout, its case and how its values are passed: `SELECT *` in the place of the same columns by name counts as a change.
- **No proof is not a guarantee.** HELD means only that a few hundred inputs and a few dozen planted bugs found nothing. Where none of its inputs ran a changed line, llmproof says so, naming the line: there it tried nothing.
- **Task checks are a model's reading of the task.** They can be wrong, so they are reported apart and count only with `--count-task-checks`. They send the intent and the old code of the changed functions to your agent, and through it to whoever runs the model. Their guard sees what Python reports: a C extension of your own code that opens files itself can still read them. A function of yours that evaluates a string, or looks up an attribute by name, runs whatever string a check passes it, in the guard's own process, where that code can work against the guard. Task checks are Python only for now.
- **A task example is text someone pasted.** It may show what another version gave, so it is reported apart and never counts. Its steps call your code, numpy, pandas, scipy, sympy and mpmath with the guard on, and use those libraries whole: a function that reads a file, as pandas' `read_csv` does, reads what the guard allows (your project's files but `.git` and `.env`, and Python's own), and one that evaluates a string, as sympy's `sympify` does, or looks up an attribute by name, as pandas' `eval` does, runs whatever that string says. Such code runs in the guard's own process, where it can work against the guard, which sees only what Python reports. So run examples from strangers only where their code could run anyway, such as a CI job with no secrets.
- **What your code does with a program's answer is for your tests to check.** llmproof starts none, so it compares what your code asks `ffmpeg` for, and not what it makes of what `ffmpeg` says.
- **Your own tests change your files, and start programs, for real.** llmproof runs them as pytest does, in your project, so a test that writes a file there still does. So does a C library that opens a file itself by its full path, such as OpenCV or HDF5. The Go that llmproof calls has no copies either, and what it starts does start.
- **Some packages written in C connect by themselves.** llmproof refuses the database drivers it knows. A client it doesn't know, such as one for Kafka or ZeroMQ, still reaches a program on your machine, or another machine, unless you pass `--isolate`.
- **A JavaScript package's native code opens files itself,** past Node and its permission model. llmproof knows the usual ones: what `node:sqlite`, better-sqlite3, sqlite3, libsql, LevelDB and sharp open are copies too. One it doesn't know, such as DuckDB or LMDB, changes your real files, unless you pass `--isolate`.
- **A file over 20 MB is read and never copied.** A call that changes one gets an error, and is left out, with a note. So is one whose result rests on a file llmproof keeps from your code.
- **It is not a sandbox unless you pass `--isolate`,** which works on Linux and Windows. Without it, llmproof runs your code with your permissions. See [SECURITY.md](SECURITY.md).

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
