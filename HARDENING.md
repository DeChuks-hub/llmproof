# Hardening llmproof before it goes public

**Goal.** Make llmproof provably secure and error-free before the repository is public. It's done when every gate in [Gates](#gates) passes with evidence, and every fix has a test that failed before it.

**Rules.**
- Work inline.
- Write the test first, and make one fix per commit.
- Never weaken, skip or delete a test.
- Never silence a warning without a written reason.
- The runtime stays standard-library only.
- Run strangers' code only in CI with `permissions: {}`, or in a throwaway folder.

**Status.** `todo`, `doing`, `done` (with the commit), or `decision` (the owner's call; see the end).

## 1. Known bugs first

| # | Item | Risk | Fix | Test | Status |
|---|---|---|---|---|---|
| K1 | Temp folders leak: 114,046 `llmproof-*` folders in %TEMP% on 29 Oct | Fills the disk. Leftover copies of project code and secrets-adjacent files. Silent failures | Child TEMP/TMP/TMPDIR inside the workspace. Windows retry after clearing read-only. Report cleanup failures. A safe sweep (only `llmproof-*`, older than 24 h, this user's, not in use, never following links) | Kill a run at each phase: at most one folder left. 500 quick runs leave zero | done: `tests/test_temp_leak.py` (the kill test left 2, 2 and dozens of folders before). Follow-up: the first sweep removed any day-old `llmproof-*` folder, such as this project's own `llmproof-llmshift` clone; it now removes only workspaces llmproof made, and never one kept with `--keep` |
| K2 | False alarms from the real-repos run | A wrong proof destroys trust in the rest | Regression tests for the 4 found, and a false-alarm corpus checked on every CI run | The corpus test | todo |
| K3 | Platform-equivalent planted bugs (m8: `rstrip`→`lstrip` on Windows paths) | A full test run for nothing, and "survived" claims that can't be proven | Detect and skip planted bugs that change nothing on this platform | A planted bug equivalent here is skipped, and costs no test run | todo |

## 2. Threat model and its controls

The threat model itself goes in SECURITY.md:
- what llmproof contains (accidents);
- what it does not contain (malicious code);
- who could attack it: a malicious repository or pull-request author, a prompt-injected agent driving the MCP server or the hook, a poisoned `.llmproof/` committed into a repository, someone else on a shared machine, and the supply chain.

| # | Control | Risk | Fix | Test | Status |
|---|---|---|---|---|---|
| T1 | Environment secrets (`sandbox.scrub`, `--keep-env`) | A token reaches the code under test | Any OS, any letter case. Only the CLI flag lets one through, never repository config | Planted fake tokens on every path | todo |
| T2 | Redaction (`redact.py`) | A secret in a report, comment, SARIF file or log | Redact every output path | Planted fake tokens in each output | todo |
| T3 | Network block (Python, JS, Go harnesses) | Code under test calls out | Block what can be blocked; document the rest | Bypass attempts: subprocess curl, ctypes, DNS, Node, Go | todo |
| T4 | Limits: memory, processes, CPU, output size, orphans | A hog, fork bomb or flood takes the machine down; processes outlive the run | Windows job object with KILL_ON_JOB_CLOSE and a memory cap; RLIMITs on POSIX; capped capture | Memory hog, fork bomb, output flood, `setsid`/detached children, timeout and Ctrl+C leave no orphans | todo |
| T5 | Filesystem | Writes outside `.llmproof/` and the workspace; following a link out | `own_folder` refuses symlinks and junctions/reparse points. File names from repository content sanitised (`../`, absolute, reserved names, long paths, Unicode). TOCTOU reviewed. `link_packages` junctions removed without reaching into `node_modules` | One test per case | todo |
| T6 | Untrusted `.llmproof/` contents (cache, history, session, seeds, keep, findings) | A committed file skips a check, fakes PROVEN or a badge, or runs code | Schema-checked JSON with size caps, never executed. Caches tied to content hashes | Poisoned files of each kind | todo |
| T7 | Output injection: comments, Markdown, SARIF, gallery, badge, browse, terminal, Actions logs | Markdown/HTML injection, @mentions, links, ANSI escapes, `::` workflow commands | Escape everything built from repository strings; `::stop-commands::` around echoed text in Actions | Fuzz tests | todo |
| T8 | `mcp.py` and `hook.py` | A prompt-injected agent reads or runs outside the project; the hook loops or hangs | Paths inside the project only, no arbitrary command, capped output, repository text marked as data; the hook never loops or hangs and has an off switch | One test per rule | todo |
| T9 | `install.py` | Clobbered user config; broad permissions | Atomic merge, a backup, idempotent, an uninstall, no broad permissions | Against existing user configs | todo |
| T10 | `watch.py` and `browse.py` | Symlink escapes; code run without asking | No symlink escapes; code only on an explicit command | One test each | todo |
| T11 | The VS Code extension | Runs in an untrusted workspace; shell; webview injection | Untrusted workspaces refused, `execFile` only, strict CSP on any webview, pinned deps, `npm audit` clean, package contents checked | Security tests and `npm audit` | todo |
| T12 | `action.yml` and the workflows | A token or secret reaches pull-request code | Actions pinned by SHA, least `permissions`, values through `env:` only, no `pull_request_target`, no secrets for forks; the safe setup documented | Workflow tests | todo |
| T13 | Supply chain and release | A dependency or build step is compromised | Zero runtime dependencies; pip-audit, bandit, CodeQL, govulncheck, go vet, `twine check --strict` clean; sdist and wheel contents inspected; reproducible builds; trusted publishing dry run; versions consistent | Each tool's run, and a version-consistency test | todo |
| T14 | Before going public | Secrets or personal data in history; licences | Full-history secret scan; history size; benchmark material licences | The scan's output | todo |

## 3. Correctness

| # | Item | Risk | Fix | Test | Status |
|---|---|---|---|---|---|
| C1 | Every finding proven twice | A false alarm | Each emitted proof test re-run alone in a fresh environment: fails on new and passes on base, or the reverse | Zero false alarms is a hard gate | todo |
| C2 | Determinism | Different verdicts on the same input | Same input, identical verdicts and output twice: the demo, the 20 real repos, the 27 SWE-bench patches. They must match the README or it is updated | Repeated runs compared | todo |
| C3 | Property and fuzz tests | Parsing and escaping bugs | Hypothesis tests for: `gitdiff` (CRLF, BOM, renames, binary, no final newline, Unicode paths, empty diffs, submodules); `mutate` round-trips over Python 3.9–3.14 syntax; `render`/`report` escaping; `redact`; config parsing | Property tests | todo |
| C4 | Dogfood and mutmut on security code | A planted bug survives in sandbox, redact, gitdiff, outcomes or render | A test for each survivor, or a written reason | mutmut runs | todo |
| C5 | Failure modes | A traceback or leftovers | A clear message, a documented exit code, nothing left behind. Cases: no git, shallow clone, detached HEAD, no tests, tests failing on base, syntax errors, huge repo, read-only files, no pytest, wrong Python, spaces, Unicode and long paths, OneDrive and antivirus locks, Ctrl+C at every phase, two runs at once | One test per case | todo |
| C6 | Exit codes | Scripts misread results | Documented | Each one tested | todo |
| C7 | Performance | Slowdowns | Time per phase recorded; a perf test fails on a slowdown over 20% | The perf test | todo |
| C8 | README | Claims that don't hold | Every command, flag and number checked | A doc test or script | todo |

## Gates

| # | Gate | Evidence | Status |
|---|---|---|---|
| G1 | CI green on Windows, macOS and Linux × Python 3.9–3.14 (3.15 may fail); current Node LTS and Go stable | CI run | todo |
| G2 | Full suite 5× in random order, no flaky tests; `-W error`, no ResourceWarnings | Runs | todo |
| G3 | ruff and pyright (or mypy) on `src`: zero errors | Output | todo |
| G4 | Coverage ≥ 90% overall; 100% on sandbox, redact, the escaping code and gitdiff | Report | todo |
| G5 | bandit, pip-audit, CodeQL, npm audit, govulncheck clean, or each exception justified | Output | todo |
| G6 | Temp-leak tests pass; no orphan processes after any run | Tests | todo |
| G7 | Zero false alarms; identical verdicts on repeated benchmark runs | Runs | todo |
| G8 | Git history secret scan clean | Output | todo |
| G9 | HARDENING.md all ticked; SECURITY.md and TESTING.md updated; final report delivered | This file | todo |

## Decisions needed from the owner

None yet.
