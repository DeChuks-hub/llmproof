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
| K1 | Temp folders leak: 114,046 `llmproof-*` folders in %TEMP% on 29 Oct | Fills the disk. Leftover copies of project code and secrets-adjacent files. Silent failures | Child TEMP/TMP/TMPDIR inside the workspace. Windows retry after clearing read-only. Report cleanup failures. A safe sweep (only `llmproof-*`, older than 24 h, this user's, not in use, never following links) | Kill a run at each phase: at most one folder left. 500 quick runs leave zero | done: f3b2c37; follow-ups 3274e51 (the sweep removed any day-old `llmproof-*` folder, such as this project's own `llmproof-llmshift` clone; now only workspaces llmproof made, never one kept with `--keep`), 3189d97 (a test left a workspace on every run; each test session now has its own temporary folder and fails if one is left), cfc3e91 (each run's temporary files go when it ends), 7d58142 (paths past 260 characters on Windows), d7c6c76 (a workspace's markers go last, so a half-removed one is still swept). 500 quick runs: `LLMPROOF_LEAK_RUNS=500` (20 on every run) |
| K2 | False alarms from the real-repos run | A wrong proof destroys trust in the rest | Regression tests for the 4 found, and a false-alarm corpus checked on every CI run | The corpus test | done: 6b1d4a9 (`tests/false_alarms/`, 10 cases, default settings, every CI run). It found three more false alarms at once: 4c75c4a (C1) |
| K3 | Platform-equivalent planted bugs (m8: `rstrip`→`lstrip` on Windows paths) | A full test run for nothing, and "survived" claims that can't be proven | Detect and skip planted bugs that change nothing on this platform | A planted bug equivalent here is skipped, and costs no test run | done: eca9393, a regression test on the m8 shape; the fix is A3 (replay first), and the test fails with the skip turned off |

## 2. Threat model and its controls

The threat model itself goes in SECURITY.md:
- what llmproof contains (accidents);
- what it does not contain (malicious code);
- who could attack it: a malicious repository or pull-request author, a prompt-injected agent driving the MCP server or the hook, a poisoned `.llmproof/` committed into a repository, someone else on a shared machine, and the supply chain.

| # | Control | Risk | Fix | Test | Status |
|---|---|---|---|---|---|
| T1 | Environment secrets (`sandbox.scrub`, `--keep-env`) | A token reaches the code under test | Any OS, any letter case. Only the CLI flag lets one through, never repository config | Planted fake tokens on every path | done: 9dd2395, 1e1a93d. `go version`, `node --version` and the `--python` check got environments without the scrub, or without `--keep-env`; a workspace's VS Code settings could pass `--keep-env`. Any letter case and a project's own pyproject.toml: held already |
| T2 | Redaction (`redact.py`) | A secret in a report, comment, SARIF file or log | Redact every output path | Planted fake tokens in each output | done: 09ca094. A token planted in a return value, an error and a test's output reaches none of: terminal, JSON, Markdown, SARIF, last.json, history, the hook, the MCP reply. Held already |
| T3 | Network block (Python, JS, Go harnesses) | Code under test calls out | Block what can be blocked; document the rest | Bypass attempts: subprocess curl, ctypes, DNS, Node, Go | done: 3c721aa. curl, pip, git, Go's HTTP client and Node's fetch, started by a test, now fail at a dead proxy on this machine. Not blocked, and documented: code that opens its own connections (Go's net.Dial, ctypes, `_socket`) |
| T4 | Limits: memory, processes, CPU, output size, orphans | A hog, fork bomb or flood takes the machine down; processes outlive the run | Windows job object with KILL_ON_JOB_CLOSE and a memory cap; RLIMITs on POSIX; capped capture | Memory hog, fork bomb, output flood, `setsid`/detached children, timeout and Ctrl+C leave no orphans | done: 3fcac30 (+ cfc3e91, d633135 for macOS, where ps needs -E: confirmed by CI). Output read as it comes (last 64 KB); a job object (KILL_ON_JOB_CLOSE, 256 processes, memory) per run on Windows; RLIMIT_AS and RLIMIT_NPROC on Linux; the process group and token-marked stragglers stopped on Linux and macOS; Ctrl+C stops every run. macOS has no memory or process cap (documented) |
| T5 | Filesystem | Writes outside `.llmproof/` and the workspace; following a link out | `own_folder` refuses symlinks and junctions/reparse points. File names from repository content sanitised (`../`, absolute, reserved names, long paths, Unicode). TOCTOU reviewed. `link_packages` junctions removed without reaching into `node_modules` | One test per case | done: 897da08. Junctions anywhere in `.llmproof`, and links at any file name llmproof writes there, are refused or replaced, never written through; writes are whole (temp file + rename). TOCTOU: a process running alongside with your permissions can still race it, and can do anything you can anyway |
| T6 | Untrusted `.llmproof/` contents (cache, history, session, seeds, keep, findings) | A committed file skips a check, fakes PROVEN or a badge, or runs code | Schema-checked JSON with size caps, never executed. Caches tied to content hashes | Poisoned files of each kind | done: 605c8a4 (history and the VS Code last result), on top of the tracked-cache and tracked-session checks (`test_a_planted_bug_cache_that_git_tracks_is_never_trusted`, `..._session_...`). Nothing in `.llmproof` is ever run |
| T7 | Output injection: comments, Markdown, SARIF, gallery, badge, browse, terminal, Actions logs | Markdown/HTML injection, @mentions, links, ANSI escapes, `::` workflow commands | Escape everything built from repository strings; `::stop-commands::` around echoed text in Actions | Fuzz tests | done: 1881418, and a follow-up the final security review found: the folded test's file name sat in an HTML block, where backticks make no code span, and a comment cut to GitHub's limit could end inside a code span, leaving the rest as Markdown. Both fixed, tests first |
| T8 | `mcp.py` and `hook.py` | A prompt-injected agent reads or runs outside the project; the hook loops or hangs | Paths inside the project only, no arbitrary command, capped output, repository text marked as data; the hook never loops or hangs and has an off switch | One test per rule | done: ef82881 (+ 897da08 for the hook's state file) |
| T9 | `install.py` | Clobbered user config; broad permissions | Atomic merge, a backup, idempotent, an uninstall, no broad permissions | Against existing user configs | done: 9906a51 |
| T10 | `watch.py` and `browse.py` | Symlink escapes; code run without asking | No symlink escapes; code only on an explicit command | One test each | done: ce208f5. browse ran a test through a linked findings folder |
| T11 | The VS Code extension | Runs in an untrusted workspace; shell; webview injection | Untrusted workspaces refused, `execFile` only, strict CSP on any webview, pinned deps, `npm audit` clean, package contents checked | Security tests and `npm audit` | done: 9dd2395 (settings), 605c8a4 (last result), 2819778 (pins, package). No web views, so no CSP to set; `npm audit`: 0 vulnerabilities |
| T12 | `action.yml` and the workflows | A token or secret reaches pull-request code | Actions pinned by SHA, least `permissions`, values through `env:` only, no `pull_request_target`, no secrets for forks; the safe setup documented | Workflow tests | done, held already: `tests/test_security.py` pins every action to a commit, passes values only through `env:`, keeps `pull_request` (never `pull_request_target`), gives pull-request code a read-only token and strangers' code none, and allows no cache. The safe setup is in SECURITY.md (The GitHub Action) |
| T13 | Supply chain and release | A dependency or build step is compromised | Zero runtime dependencies; pip-audit, bandit, CodeQL, govulncheck, go vet, `twine check --strict` clean; sdist and wheel contents inspected; reproducible builds; trusted publishing dry run; versions consistent | Each tool's run, and a version-consistency test | done in CI, green at 0e8ed28: the release files built twice come out byte for byte the same, `twine check --strict` passes (after 0e8ed28 pinned hatchling: twine 6.1.0 couldn't read metadata 2.5), the wheel holds only llmproof and the source archive no local state or credential; `go vet` and `govulncheck` clean; versions consistent (npm's spelling of a release candidate too). Trusted-publishing dry run: at first release, as the release candidate in RELEASING.md (a private repository can't make artifact attestations) |
| T14 | Before going public | Secrets or personal data in history; licences | Full-history secret scan; history size; benchmark material licences | The scan's output | done, with one decision: the full history (70 commits, 3.1 MiB) holds no secret; hits were test fixtures, lock-file hashes and example values. No third-party code is committed in `benchmarks/` (repository names and URLs only). Your personal e-mail is in pyproject.toml's authors (see decisions) |

## 3. Correctness

| # | Item | Risk | Fix | Test | Status |
|---|---|---|---|---|---|
| C1 | Every finding proven twice | A false alarm | Each emitted proof test re-run alone in a fresh environment: fails on new and passes on base, or the reverse | Zero false alarms is a hard gate | done: every finding's test already runs twice in fresh processes, against your code and against the old code or the planted bug (`checked`); 4c75c4a stops proofs that pin a crash. The corpus checks it on every run |
| C2 | Determinism | Different verdicts on the same input | Same input, identical verdicts and output twice: the demo, the 20 real repos, the 27 SWE-bench patches. They must match the README or it is updated | Repeated runs compared | doing: 034c712 (the same change twice from scratch: the same report, but for timings). The 20 real repositories and 27 SWE-bench patches run twice need CI minutes: decision 2 |
| C3 | Property and fuzz tests | Parsing and escaping bugs | Hypothesis tests for: `gitdiff` (CRLF, BOM, renames, binary, no final newline, Unicode paths, empty diffs, submodules); `mutate` round-trips over Python 3.9–3.14 syntax; `render`/`report` escaping; `redact`; config parsing | Property tests | done for escaping and redaction: cfdb768 (Hypothesis: plain text, code spans, a hostile report never outside code, tokens anywhere redacted). The diff parser, file names, recipes and input plans already had theirs. Not yet: mutate over Python 3.9-3.14 syntax, and config parsing |
| C4 | Dogfood and mutmut on security code | A planted bug survives in sandbox, redact, gitdiff, outcomes or render | A test for each survivor, or a written reason | mutmut runs | todo: mutmut needs installing (decision 3); dogfood runs on every pull request (the `dogfood` CI job) |
| C5 | Failure modes | A traceback or leftovers | A clear message, a documented exit code, nothing left behind. Cases: no git, shallow clone, detached HEAD, no tests, tests failing on base, syntax errors, huge repo, read-only files, no pytest, wrong Python, spaces, Unicode and long paths, OneDrive and antivirus locks, Ctrl+C at every phase, two runs at once | One test per case | doing: 06270b2 (a --python that won't start ended in a traceback), 9d90113 (two checks of one project at once could drop each other's proofs: one check of a project at a time). A shallow clone without the base, a detached HEAD, spaces and non-ASCII in the path held. Ctrl+C: 3fcac30; antivirus locks: K1's held-file test. Not yet: no pytest, OneDrive, Ctrl+C in every phase |
| C6 | Exit codes | Scripts misread results | Documented | Each one tested | done: 0 HELD, 1 PROVEN, 2 STOPPED and 130 for Ctrl+C, in the README (f6cd5be, which found 130 missing) and tested (the CLI tests; 130 in 55671d2) |
| C7 | Performance | Slowdowns | Time per phase recorded; a perf test fails on a slowdown over 20% | The perf test | todo. The before/after times on llmshift are measured (see the final report); a test that fails on a 20% slowdown isn't written: wall time on shared CI machines varies by more than that, so it should count work (processes started, test runs) instead |
| C8 | README | Claims that don't hold | Every command, flag and number checked | A doc test or script | doing: f6cd5be checks every command and flag the README names, and the exit codes. Not yet: its numbers |

## Gates

| # | Gate | Evidence | Status |
|---|---|---|---|
| G1 | CI green on Windows, macOS and Linux × Python 3.9–3.14 (3.15 may fail); current Node LTS and Go stable | CI run | doing: CI green on Linux (3.9, 3.11, 3.13), Windows and macOS (3.13), Node 24 (9d90113), and the VS Code extension. The full matrix (full.yml) waits for decision 1 |
| G2 | Full suite 5× in random order, no flaky tests; `-W error`, no ResourceWarnings | Runs | todo: full.yml's random-order job, waiting for decision 1 |
| G3 | ruff and pyright (or mypy) on `src`: zero errors | Output | doing: ruff clean (1212766). mypy reports 145 errors in 17 files, mostly Optional values used without a check and loosely typed AST nodes |
| G4 | Coverage ≥ 90% overall; 100% on sandbox, redact, the escaping code and gitdiff | Report | doing: coverage runs on Linux 3.13 in CI; no threshold set yet |
| G5 | bandit, pip-audit, CodeQL, npm audit, govulncheck clean, or each exception justified | Output | done for Bandit, pip-audit, npm audit (0), go vet and govulncheck, the release files' checks (all green, 0e8ed28). CodeQL runs on its weekly schedule |
| G6 | Temp-leak tests pass; no orphan processes after any run | Tests | done: test_temp_leak.py and test_limits.py pass on Windows, Linux and macOS |
| G7 | Zero false alarms; identical verdicts on repeated benchmark runs | Runs | doing: zero false alarms in the corpus on every run; repeated benchmark runs wait for decision 2 |
| G8 | Git history secret scan clean | Output | done: the full history (70 commits) holds no secret; see T14 |
| G9 | HARDENING.md all ticked; SECURITY.md and TESTING.md updated; final report delivered | This file | doing: SECURITY.md, TESTING.md and this file are up to date; the final report is delivered with this work |

## Decisions needed from the owner

1. **The full CI run (G1, G2).** `full.yml` runs every system with Python 3.9 to 3.15, and the suite five times in random order with warnings as errors. It costs about 1,300 billed minutes of the 2,000 a month (macOS counts ten times, Windows twice). Start it once?
2. **Repeated benchmark runs (C2, G7).** Identical verdicts on the 20 real repositories (about 190 billed minutes a pass, run twice) and the 27 SWE-bench patches. Spend those minutes?
3. **Dev tools on the laptop.** ruff, mypy and pytest-cov (and mutmut for C4) now run only in CI. Installing them in `.venv` (about 30 MB from PyPI) would let lint and coverage run here too. Install them?
4. **Your e-mail address.** `pyproject.toml` lists your Gmail address as the author, so PyPI and GitHub would show it. Keep it, or use your GitHub no-reply address?
5. **A trusted-publishing dry run (T13).** It needs TestPyPI (which is publishing) or a release workflow run that makes attestations. Which, if any?
