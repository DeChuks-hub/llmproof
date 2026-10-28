# Security

## Reporting a vulnerability

Please report it privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability**. Please don't open a public issue for it.

The report goes only to the maintainer. Fixes ship in a new release, and the CHANGELOG names the advisory.

Only the latest release gets security fixes.

## How llmproof is kept safe

- **Tests on every run.** `tests/test_security.py` runs with the rest of the tests, including from the source archive. It fails if llmproof's own code:
  - uses `exec`, `eval`, `compile` or `__import__`, or contains such a call even as text;
  - imports code by name anywhere except the harness (see below);
  - starts a process through a shell, or from a single command string instead of a list;
  - uses pickle, an unsafe YAML loader, `tempfile.mktemp`, or turns off certificate checks;
  - contains `0.0.0.0` or hidden bidirectional text;
  - lets the harness or the pytest plugin depend on anything outside the standard library.
- **Scans on every push and pull request, and every Monday.** The `security` workflow runs [Bandit](https://bandit.readthedocs.io/) (any medium or high finding fails the run), `pip-audit`, and the tests above. GitHub's CodeQL scans the Python code and the workflows.
- **Releases wait for the scans.** `release.yml` runs the same scans and publishes to PyPI only if they pass. Releases use PyPI trusted publishing, so no upload token exists to leak.
- **Dependency updates.** Dependabot opens a pull request each week for updated actions. llmproof has no runtime dependencies.

## Code that llmproof runs on purpose

llmproof finds bugs by running code. Everything it runs, runs with your permissions.

- **Your changed functions.** A separate Python process (the harness) imports the module you changed, the way pytest imports your tests, and calls the changed functions on generated inputs.
  - Each call has a time limit. The process runs in an empty temporary folder (each function in one of its own), writes no `.pyc` files, and refuses network connections to anything but your own machine.
  - The base version of your code is copied from git's object store (`git ls-tree` and `git cat-file`) into a temporary folder. Your working tree and index are never touched.
- **Your test suite.** It runs once to see which tests reach the changed lines, then once per planted bug, with the network refused the same way.
  - A planted bug is written to a file in a temporary folder. Python's own source loader reads it in place of your module, for that run only. Your files are never edited, so an interrupted run cannot leave a bug behind.
  - The tests your change added also run against the old version of your source, loaded the same way. For names that are new in the change, llmproof appends stand-ins that raise `NotImplementedError`. They are written to the same temporary file, never to your project.
- **The tests llmproof writes.** They are written as files in `.llmproof/findings/` and run by pytest in a separate process, in a temporary folder.

llmproof never hands a string of code to the interpreter and never starts a process through a shell. Every process gets an argument list and a time limit.

**Secrets stay out of reach.** Every process llmproof starts gets an environment without the variables that look like credentials. That covers names containing `TOKEN`, `SECRET`, `PASSWORD`, `API_KEY` or `CREDENTIAL`, names ending in `_KEY` or `_DSN`, and `DATABASE_URL`. It also covers everything starting `AWS_`, `AZURE_`, `GCP_`, `GITHUB_`, `GH_`, `NPM_`, `PYPI_` or `TWINE_`. The report lists the names it hid, never their values. `--keep-env NAME` lets one through when your tests really need it.

**Intent text is data.** Commit messages, pull-request text and the agent's task are searched for function names and numbers. They are never run.

**This is not a sandbox.** Refusing network connections stops accidental calls. It does not stop code that is trying to get around it. Only run llmproof on code you would run your own tests on.

- For code you don't trust (a pull request from a stranger), run llmproof in a container, or in a CI job that has no secrets.
- In GitHub Actions, run it on `pull_request`, not `pull_request_target`. On `pull_request`, a pull request from a fork gets no secrets and only a read-only token.

## The GitHub Action

The Action splits the work in two, so a pull request's code never runs next to a token that can write.

- **The check** (`examples/workflows/llmproof.yml`) runs the pull request's code.
  - Its token has `contents: read`, and checkout doesn't leave the token in `.git/config`.
  - It writes nothing to GitHub but an artifact holding `report.json`.
- **The comment** (`examples/workflows/llmproof-comment.yml`) runs on `workflow_run`, with permission to comment, and treats the artifact as untrusted.
  - It never checks out or runs the pull request.
  - It asks GitHub which pull request the commit belongs to; the artifact is never asked.
  - llmproof re-renders the comment from the JSON. Every field is type-checked and cut to length, and every value goes inside a code span. So a malicious report can't mention people, inject HTML, or post text of its choosing.
- **Inputs** reach the Action's scripts through environment variables, never by being pasted into the script. A test enforces it.
- `llmproof mcp` only checks folders inside the project it was started in. It refuses test arguments that look like command-line options.

## The real-repository benchmark

`.github/workflows/real-repos.yml` measures llmproof on other people's repositories, so it runs strangers' code: their setup scripts and their tests. It runs only when started by hand.

- **Only the first job can read this repository,** and it runs nothing but llmproof's own code. It builds llmproof and records the SHA-256 of every file it hands on.
- **Each repository runs on its own throwaway machine,** with a token that has no permissions and no secrets. The job checks llmproof's files against those hashes before it installs them.
- **No workflow in this repository uses a cache,** so a malicious repository has none to poison for a later release.
- **The summary reads what those jobs hand back as data.** Every field is type-checked, cut to length and escaped.
- `tests/test_security.py` enforces each of these rules.

llmproof makes no network calls of its own, and it stores no secrets.
