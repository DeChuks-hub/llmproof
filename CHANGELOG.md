# Changelog

## 0.1.0 (not released yet)

First version, for Python projects.

- `llmproof check` gives one verdict:
  - **PROVEN:** failing tests.
  - **HELD:** no proof, and exactly how much was tried.
  - **STOPPED:** the check could not run, and why.
- It finds these, each with a pytest file that llmproof has run twice in fresh processes:
  - behaviour changes against the base commit;
  - crashes and wrong return types in new functions;
  - new tests that can't fail;
  - planted bugs your tests miss.
- Intent comes from `--intent`, the commit messages, the pull request, or the agent's task. A behaviour change in a function the intent names is listed, but not counted.
- Every breaking input is shrunk, and each finding names the changed line it runs.
- `--json` gives a fix packet per finding.
- `llmproof review` is the same check, advisory, with `--markdown` for pull-request comments.
- Secret-looking environment variables never reach the code under test.
- Inputs come from the project's own tests (literal calls to changed functions), as well as typical calls, edge cases and seeded random values.
- Planted-bug results are cached, and planted bugs run in parallel.
- `llmproof install claude|cursor|vscode|copilot|gemini|aider|codex` connects an agent in one command. There is also a Claude Code plugin.
- The GitHub Action (`DeChuks-hub/llmproof@v0`) comments on pull requests. It uses two workflows, so pull-request code never runs next to a token that can write. `llmproof render` turns a saved result into the comment.
- `benchmarks/` measures catches, false alarms and time on patches whose correctness is known.
- `benchmarks/realrepos.py` and the `real-repos` workflow run llmproof on 20 real repositories' AI-written commits, on GitHub's throwaway machines, with no token permissions and no secrets.
- From the first batch of those repositories:
  - A changed module that no longer imports, where the old version did, is proven with a test that imports it. A merged agent pull request had deleted a helper its package's `__init__` still imported.
  - When none of the changed code can be imported, the check stops and says why. It used to report HELD after checking nothing.
  - A function that passes on `*args` or `**kwargs` is not blamed for argument errors, since llmproof leaves those empty.
  - A change that shows only on inputs using a value the intent names ("Converter 3.19") is listed as asked for.
  - Long values that start alike are shown from where they differ.
  - A new kind of planted bug deletes an entry of a list, set or dict written one per line. llmproof says when it can plant no bugs at all.
  - Notes about errors say the file and line they were raised at.
- From batches 2 to 4:
  - The old version is copied whole from git's object store. The export used to keep only Python and a few data file types, so old code that read a `.js` file failed only inside llmproof: a false "behaviour changed".
  - Every process, and every function inside it, runs in an empty folder of its own. A session file one run wrote used to leak into the next.
  - A `KeyError` for a key missing from a dict llmproof made up is not a crash, since a hint like `list[dict]` doesn't say which keys a function needs.
  - A test file that can't be imported no longer stops the rest of the suite; a note names it.
  - Pytest settings that name a plugin this Python lacks (`--cov`) are left out, with a note.
  - When the whole suite is too slow, the test files that import a changed module run instead.
  - A difference caused by a relative path missing from llmproof's empty working folder says so.
  - The line recorder switches off when the test session ends. Left on, it raised `'NoneType' object is not callable` while Python shut down.
  - Notes about a test run that won't start quote pytest's own error line, and the note about leftover planted bugs says "fix these first" only when there is something to fix.
- From the final pass over all 20:
  - An import that fails on a name the change deleted is proof, even where the old version can't be imported here. semantic-link-labs's old version needs Microsoft Fabric. The test runs on the new code only, and the report says so.
  - Relative imports reach into folders without an `__init__.py`: `routes/chat.py` that imports `..models` is `api.routes.chat`.
  - A crash on a key missing from a dict llmproof made up is set aside again after shrinking, which can take the key out of the input.
  - `realrepos.py` retries installs on Python 3.12 and 3.11 when an old pin has no build for 3.13, installs extras one at a time when one won't install, and can re-check a few repositories by id.
  - Code that imports a folder above its package by name (`from app.api import x` inside `claude-tooling/app/api/`) is imported the way the project runs it, with that folder's parent on the path.
  - A check that stops because the changed code won't import suggests installing dependencies only when a package is missing; otherwise it names the error in your code, and says when the old version doesn't import either. In semantic-link-labs, the old helpers file already had a syntax error.
  - HELD after running nothing now says so: "llmproof could not run the changed function, so nothing was checked".
  - `realrepos.py` setup has a 12-minute budget. A dependency build that hung once used a job's whole 30 minutes and left no result.
- The results of the 20 are in `benchmarks/README.md`.
- `llmproof demo` runs the whole loop on a bundled project, with no API key and no network.
- `llmproof mcp` is a Model Context Protocol server for coding agents.
- `llmproof hook` is a Claude Code Stop hook: the agent can't finish while llmproof has proof.
