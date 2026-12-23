# Security

## Reporting a vulnerability

Please report it privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability**. Please don't open a public issue for it.

The report goes only to the maintainer. Fixes ship in a new release, and the CHANGELOG names the advisory.

Only the latest release gets security fixes.

## Threat model

llmproof runs the code it checks, on purpose: your tests, the bugs it plants, the replays of old and new code, `--deep`, fault injection, and the Go and JavaScript harnesses. That decides what it can protect you from.

**What it contains: accidents.** Code that does what its authors meant, but something you don't want while llmproof runs it:
- a function or test that hangs, eats memory, or floods its output;
- a stray network call, a file written where the code runs, a process left running;
- a planted bug that makes code loop, or write and delete in the wrong place.

Time limits, memory caps, refused connections, throwaway folders, and never editing your files stop these. `HARDENING.md` lists each control with the test that proves it.

**What it does not contain: code written to attack you.** Every process llmproof starts runs with your permissions. Code that means harm can read your files, start other programs, reach the network in ways llmproof doesn't block, and outlive the run. Only an isolation boundary stops that: `--isolate` (Linux and Windows, below), a container, a virtual machine, or a CI job with no secrets. Run llmproof on code you don't trust only there.

**Who might attack it, and what stands in the way:**

| Who | What they might try | What stops it | What is left to you |
|---|---|---|---|
| The author of a repository or pull request | Code that steals a token or calls out when llmproof runs it | Secret-looking variables never reach the code. Python and JavaScript connections and lookups to other machines are refused, and anything else a run starts is sent to llmproof's own proxy, which refuses every request. Every process has a time limit and a memory cap, a run can't start more than 256 processes, and nothing a run starts outlives it (on macOS, see below). With `--isolate`, the code runs in the system's sandbox: no network at all, writes only in the check's workspace, and your home folder out of reach | Without `--isolate`, malicious code still runs with your permissions: check untrusted pull requests with `--isolate`, or only in CI on `pull_request`, with no secrets |
| The same author, through text | A function name, value or error message that puts Markdown, HTML, @mentions or links into a pull-request comment, escape codes into your terminal, or workflow commands into GitHub's log | The comment is rebuilt from type-checked JSON: every value is cut to length and put in a code span, and titles and labels are llmproof's own words. The terminal gets each value on one line, with control characters made visible. In GitHub Actions' log, workflow commands are stopped while the report prints | Nothing, if the escaping holds; tests try to break it |
| A coding agent driving `llmproof mcp` or the hook, after a prompt injection | Checking folders outside the project, passing options as test paths, running a command | Paths must resolve inside the project, and test paths can't start with `-`. There is no command parameter. A reply holds 1 MB at most and says that the project's text in it is data. The hook lets the agent stop when the same proofs come back after a retry, or after three retries in a row. It waits 10 seconds at most: the check goes on in a process of its own, below normal priority, searches for 540 seconds at most, and gives way to the check of a newer stop. The background entry that reports the check later trusts no record git tracks, and reads each result as untrusted data. `LLMPROOF_HOOK=off` switches both off. A workspace's VS Code settings can't pass llmproof options | The agent itself can still run code; llmproof doesn't make an agent safe |
| The text of the intent, through the checks your agent writes (`--task-checks`, off unless you turn it on) | A prompt injection in an issue or pull request that makes the agent write a check that deletes files, starts a program, calls out, or reads a secret into the report; an answer committed into `.llmproof/` that chooses the checks | The agent gets its prompt on standard input, never as an argument, and `claude` runs with no tools and no settings files. Its answer runs only if all of it passes an allowlist: the changed modules' functions and classes, a few pytest helpers, and standard modules that reach no files, processes or network, each used only as `module.name`; no `open`, no attribute that starts with `_`, no setting or deleting an attribute, nothing of yours while the file loads. In the file llmproof writes, each builtin a check may not use refuses until the check binds that name itself, so no trick of scope reaches the real one. As a check runs, each attribute it reads and each name it imports is checked as well: no module other than those it may import, and no builtin it may not use, however it is reached (a class of yours that keeps `sys` gives no way to it). From the moment the first check's file loads until the run ends, a guard in the process refuses processes, signals, native code and the network, and writes outside the run's temporary folder (llmproof's own record of the run aside), a folder it takes as pytest starts, not from the environment as the run goes. So what a check leaves behind for pytest to call later is guarded too. It also refuses reads outside the project, Python's own folders and that folder, and reads of `.git` and `.env` files inside the project. A cached answer git tracks is never read. A task check never changes the verdict unless you add `--count-task-checks` | The agent sees the intent and the old code of the changed functions. The guard sees what Python's audit hooks report. A C extension of your code that opens files itself isn't stopped, and neither is code that starts a process in a way Python doesn't report (on Linux, through `_posixsubprocess`). A check can reach such code only through a function of yours that evaluates a string or looks up an attribute by name, and such a function runs what the check passes it in the guard's own process, where it can work against the guard. Turn task checks on only for intents you trust, or in CI with no secrets |
| The text of the intent, through the example it shows (`--task-examples`, off unless you turn it on) | A `>>>` session in an issue or pull request that deletes files, starts a program, calls out, or reads a secret into the report | No model reads it. The session runs only if every line of it passes an allowlist: imports from your packages, numpy, pandas, scipy, sympy, mpmath and the standard modules task checks may use; otherwise the task checks' rules, and no classes, decorators or exceptions caught under a builtin's name. As it runs, each attribute a step reads and each name it imports is checked as well: no module other than those, and no builtin an example may not use, however it is reached (a module of yours that imports `sys` gives no way to it). In the file llmproof writes, each builtin an example may not use refuses until the example binds that name itself. It runs with the task checks' guard on from its first line, and what it shows is redacted like the rest of a report. It never changes the verdict | Its lines call your code and the libraries it may import, which it uses whole: a function that reads a file, as pandas' `read_csv` does, reads what the guard allows (your project's files but `.git` and `.env`, and Python's own), and one that evaluates a string, as sympy's `sympify` does, or looks up an attribute by name, as pandas' `eval` does, runs whatever the string says, with only the guard around it, in the guard's own process, where such code can work against it; and the guard has the limits in the row above. Turn task examples on only for text you trust, or in CI with no secrets |
| A `.llmproof/` folder committed into a repository | A cache that marks every planted bug "caught", a session listing findings no run made, a link or Windows junction that sends llmproof's writes elsewhere | Caches, sessions and histories git tracks are never read, nor is a last result in VS Code. A folder that is, or holds anywhere inside it, a link or a junction is refused, and each file llmproof writes there replaces whatever stands at its name instead of writing through it. Nothing in the folder is ever run | Nothing |
| Someone else on the same machine | Reading the copies of your code in a workspace, or planting folders for the sweep | Workspaces are private to you (`mkdtemp`). The sweep removes only your own unlocked workspaces, and never follows a link | A shared temporary folder whose permissions an administrator loosened |
| The supply chain | A compromised dependency, action or release step | No runtime dependencies. Actions pinned to full commits. Scans before every release. Trusted publishing with signed attestations | Checking the attestation of a file you download |

**Known gaps** (each has a row in `HARDENING.md`):
- Without `--isolate`, code that opens connections itself, without Python's or Node's socket modules or an HTTP client that heeds proxy settings, can still reach the network: Go's `net.Dial`, `ctypes`, Python's `_socket` (T3). `--isolate` stops that on Linux and Windows (T17).
- macOS offers a process no cap on its memory or on how many processes it starts, so runs there have neither. It has no `--isolate` yet either.

## How llmproof is kept safe

- **Tests on every run.** `tests/test_security.py` runs with the rest of the tests, including from the source archive. It fails if llmproof's own code:
  - uses `exec`, `eval`, `compile` or `__import__`, or contains such a call even as text;
  - imports code by name anywhere except the harness (see below);
  - starts a process through a shell, or from a single command string instead of a list;
  - uses pickle, an unsafe YAML loader, `tempfile.mktemp`, or turns off certificate checks;
  - contains `0.0.0.0` or hidden bidirectional text;
  - lets the harnesses, the JavaScript resolver or the pytest plugin depend on anything outside their language's own library.
- **Scans on every push and pull request, and every Monday.** The `security` workflow runs [Bandit](https://bandit.readthedocs.io/) (any medium or high finding fails the run), `pip-audit`, and the tests above. GitHub's CodeQL scans the Python code and the workflows.
- **Releases wait for the scans.** `release.yml` runs the same scans and publishes to PyPI only if they pass. Releases use PyPI trusted publishing, so no upload token exists to leak.
- **Every release file can be traced to its build.** Each wheel and source archive carries signed attestations of the commit and workflow that built it: PEP 740 attestations on PyPI, and GitHub build provenance plus a CycloneDX bill of materials (`llmproof.cdx.json`, from a clean install of the wheel). Check a file you downloaded with `gh attestation verify <file> --repo DeChuks-hub/llmproof`.
- **Dependency updates.** Dependabot opens a pull request each week for updated actions. llmproof has no runtime dependencies.

## Code that llmproof runs on purpose

llmproof finds bugs by running code. Everything it runs, runs with your permissions.

- **Your changed functions.** A separate Python process (the harness) imports the module you changed, the way pytest imports your tests, and calls the changed functions on generated inputs.
  - Each call has a time limit, which holds even while one long C call keeps the interpreter busy: faulthandler's timer, a thread that needs no interpreter, ends the process, and the call counts as a timeout. The process writes no `.pyc` files, and refuses network connections to anything but your own machine.
  - What a call changes, it changes in copies (`_files.py`). The code finds your files where they are, by any path. The first time it opens one to write, renames it, deletes it or changes a SQLite database, llmproof copies the file into its temporary folder, and the code works on that copy until the call ends. This covers `open`, `os`, `pathlib`, `shutil`, `tempfile`, `sqlite3` and the processes your code starts with `multiprocessing`. A change made by any other way that Python reports, and one to the Windows registry, is refused. Files over 20 MB are read and not copied, so changing one fails.
  - It stops accidents, and is no boundary: a C library that opens a file itself by its full path, and a program your code starts, still reach your files. `--isolate` stops those.
  - The base version of your code is copied from git's object store (`git ls-tree` and `git cat-file`) into a temporary folder, and the old version finds each file the change touched there, by the path it has in your project. Your working tree and index are never touched.
- **Your test suite.** It runs once to see which tests reach the changed lines, then once per planted bug, with the network refused the same way.
  - A planted bug is written to a file in a temporary folder. Python's own source loader reads it in place of your module, for that run only. Your files are never edited, so an interrupted run cannot leave a bug behind.
  - The tests your change added also run against the old version of your source, loaded the same way. For names that are new in the change, llmproof appends stand-ins that raise `NotImplementedError`. They are written to the same temporary file, never to your project.
- **The tests llmproof writes.** They are written as files in `.llmproof/findings/` and run by pytest (or `node --test`) in a separate process, the Python ones with the same copies of your files. When you run one yourself, it runs in your project for real, and its `conftest.py` puts back the files the test names in `CHANGES`, those its call changed.
- **Your agent, and the checks it writes (`--task-checks`, off unless you turn it on).** llmproof starts the command you name, with your environment, since the agent needs its sign-in. It sends the prompt on standard input and treats the answer as untrusted text. The checks are written to `.llmproof/task-checks/` and run like llmproof's own tests, but only once the allowlist passes, and with the guard on (see the threat model above).
- **Your JavaScript and TypeScript.** A separate Node process (`_jsharness.mjs`) imports the changed module and calls the changed functions, the same way. It works like the Python harness:
  - it uses only Node's own modules;
  - it refuses connections, lookups, UDP sends, `fetch` and HTTP requests to anything but this machine;
  - its heap is capped with `--max-old-space-size`, and it runs without your `NODE_OPTIONS`;
  - it builds every value from a JSON recipe, so no text is ever turned into code;
  - it loads llmproof's resolver first (`_jsresolve.mjs`, which also uses only Node's own modules), and so do the tests llmproof writes for findings. For a package your project has types for and no code (`vscode`, say), the resolver gives Node a stand-in module it writes itself. That module holds the names the declaration file exports, each checked to be a plain identifier, and quoted strings. Nothing in the declaration file runs, and any use of the stand-in throws. It also adds, after a TypeScript module's own text, an export of the value `undefined` for each name the module exports only as a type: again only names checked to be plain identifiers, and bindings of its own.

  For the old version, llmproof links your project's `node_modules` into its temporary copy of the base commit, so the old code imports the same packages. It removes those links before it deletes the copy, so the cleanup never reaches your `node_modules`.
- **Your Go.** llmproof builds its own small reader (`_goparse.go`, which uses only Go's own packages and only parses files) in a temporary folder. It then runs `go test` on the changed package with a test file of its own. That file reaches the package only through `go test -overlay`, so it is never written into your folder, and the same goes for the tests it writes for findings.
  - The test file makes each call with literal arguments and records what came back. No text is ever turned into code.
  - Go is told not to download anything: `GOPROXY=off` for modules and `GOTOOLCHAIN=local` for toolchains. A package whose modules aren't on this machine yet is reported as not built, not fetched.
  - Like `go test` itself, this compiles and runs your package's code, including its `init` functions.

llmproof never hands a string of code to the interpreter and never starts a process through a shell. Every process gets an argument list and a time limit.

**Secrets stay out of reach.** Every process llmproof starts gets an environment without the variables that look like credentials. That covers names containing `TOKEN`, `SECRET`, `PASSWORD`, `API_KEY` or `CREDENTIAL`, names ending in `_KEY` or `_DSN`, and `DATABASE_URL`. It also covers everything starting `AWS_`, `AZURE_`, `GCP_`, `GITHUB_`, `GH_`, `NPM_`, `PYPI_` or `TWINE_`, and any variable whose value looks like a credential, such as a URL holding a password or a token in a known format. The report lists the names it hid, never their values. `--keep-env NAME` lets one through when your tests really need it. The Python code llmproof calls also finds no file whose name says that it holds secrets, in your project or your home folder: `.env` and its kin, `.netrc`, `.npmrc`, `.pypirc`, private keys and keystores, a name with `credential` or `secret` in it, and what is in `.ssh`, `.aws` and the like. One that git keeps, such as `.env.example`, is part of your project and is there. Your own tests read them all, as they do under pytest.

**Secrets stay out of reports.** A finding quotes what your code returned. If that holds a secret (a token a function read from a local settings file), every report llmproof writes shows `<redacted>` in its place. That covers the terminal, the JSON fix packet, the pull-request comment, the uploaded artifact, and the reply to a coding agent. The test file in `.llmproof/findings` keeps the real value, so it stays on your machine.

**Limits on what a run can do.** Each process llmproof starts, whether it calls your functions or runs your tests, may use at most half this machine's memory (at least 2 GB; `--memory MB` changes it). A generated input such as `[0] * (2**31 - 1)`, or a planted bug that grows a list without end, then raises `MemoryError` instead of filling the machine.
- **Windows:** each run is a job object. It caps each process's memory and the run's number of processes (256), and when the run ends, times out or is stopped, closing it ends every process still in it, however it was started.
- **Linux:** the caps are `RLIMIT_AS` and `RLIMIT_NPROC`. When a run ends, llmproof stops its process group, and any process that still carries the run's token in its environment, such as a server a test started in a session of its own.
- **macOS:** a run ends as on Linux, found through `ps`, but there is no cap on memory or processes.
- A process's output is read as it comes, and only its last 64 KB is kept, so a flood can't fill memory either.
- Ctrl+C, or a stop from CI, stops every run at once, before llmproof itself stops and cleans up.

**llmproof's own folder.** `.llmproof/` holds a `.gitignore` that keeps it out of commits. llmproof refuses to use it when it, or anything inside it, is a symbolic link or a Windows junction (which a check for symbolic links misses), or any other kind of Windows reparse point, including kinds Windows adds later. The one exception is a cloud file's placeholder: OneDrive's Files On-Demand, or another sync service built on Windows's cloud files (reparse tag `IO_REPARSE_TAG_CLOUD`, or `CLOUD_1` to `CLOUD_F`). Such a file or folder is where it says it is; only its contents may still be online. A changed file kept online only is read before the check starts, which downloads it; if it can't be downloaded, with no connection for example, the check stops and names the file. Each file llmproof writes there is written whole to a new file and moved into place, so a link at that name is replaced, never followed. It never reads a planted-bug cache or a session (`session.sqlite`, what earlier runs on the same code found) that git tracks. Both are keyed by files a commit controls, so a committed cache could mark every planted bug "caught" and switch the check off, and a committed session could list findings no run made. The session keeps the real values the test files hold, so it stays on your machine too. `llmproof install` never writes through a link or a junction either. It writes each file whole or not at all, keeps a copy of what the file held in `.llmproof/backups` before it first changes it, changes nothing when run again, and never gives anything more permissions. `llmproof uninstall` takes out what it put in, and nothing else.

**Results kept in the project are data.** `llmproof stats` and `llmproof badge --stats` read `.llmproof/history.jsonl` line by line as checked data, never one git tracks or one bigger than llmproof writes. `llmproof browse` runs a test only from a real `.llmproof/findings`, never through a link, and only when you ask. The VS Code extension shows `.llmproof/last.json` only when git doesn't track it, so a commit can't put findings in your editor.

**Temporary folders go when the check does.** Each check works in one folder named `llmproof-*` in your temporary folder.
- The processes it starts get their own temporary folder inside it (TEMP, TMP, TMPDIR), one per run, removed as soon as that run ends, so pytest's folders, a nested run's and `go build`'s go with it.
- Removing it never follows a link or a Windows junction out of it, clears read-only flags, and waits briefly for a file another program holds. Clearing a flag never goes through a link either: what a link points to keeps its permissions. Anything it still can't remove is reported, never hidden.
- A run that is killed can't clean up. While a run is alive, its folder holds a lock that dies with the process. Each later check removes a few folders that are older than a day, belong to you and are unlocked, and `llmproof clean` removes all of them.
- The sweep only removes folders llmproof made for a check: named the way it names them, with its lock file or its harness inside. A folder of yours that only starts with `llmproof-` (a clone, say) is never touched, nor is a workspace you kept with `--keep`. Judging a folder never writes to it.
- On Windows, a sweep only touches a temporary folder inside your own user profile, the default.

**The old version is copied exactly.** The base commit's files are read from git's object store, so `export-ignore` and `export-subst` rules can't change them. A name that Windows reads as a path out of the folder (`a\..\..\x.py`, `C:`, `file.py:stream`) is never written.

**Intent text is data.** Commit messages, pull-request text and the agent's task are searched for function names and numbers. They are never run.

**The network, and its limits.** In the harness and in your test runs, Python and Node refuse TCP connections, UDP sends and name lookups to anything but this machine. Every process a run starts also gets `HTTP_PROXY`, `HTTPS_PROXY` and `ALL_PROXY` (and Node's `NODE_USE_ENV_PROXY`) pointing at a proxy of llmproof's own, with this machine itself left out. It listens on a free port of this machine for as long as the check runs, and answers every request, and every `CONNECT`, at once with `403 network blocked by llmproof`. So `curl`, `pip`, `git`, Go's HTTP client and Node's `fetch`, started by a test, fail here instead of reaching out. A plain-HTTP request gets that 403 as its answer, so a script that ignores HTTP errors (curl without `-f`) carries on with it.

**This is not a sandbox.** All of this stops accidental calls. It does not stop code that is trying to get around it: code that opens its own connections (Go's `net.Dial`, `ctypes`, Python's `_socket`) or ignores proxy settings still can. Only run llmproof on code you would run your own tests on, or pass `--isolate`.

**`--isolate`: the system's own sandbox.** Every process that runs your code, and every process it starts, goes in it. Each check has a sandbox of its own, and a run meant for it never runs outside it.
- **Linux: bubblewrap,** the sandbox Flatpak uses. The code runs in namespaces of its own: a network with only a loopback of its own (so nothing on this machine or beyond answers), its own processes, IPC and users. It is ended with llmproof, in a session of its own with no terminal to type into. Its root folder holds the system's folders read-only (`/usr`, `/etc`, `/opt` and the like), a `/dev`, `/proc` and `/tmp` of its own, then your project and the Python, Node or Go it runs on, read-only, and the check's workspace, the one folder it may write to. Your home folder, `/run` (D-Bus, the Docker socket, agents' sockets), `/var` and `/mnt` are not there at all. bubblewrap needs unprivileged user namespaces: a container usually has none, and Ubuntu 23.10 and later limit them with AppArmor. Where it can't start, the check stops and says so.
- **Windows: an AppContainer,** Windows' own sandbox for apps, given no capabilities: no connection leaves it, to this machine's other programs or to the network, and name lookups fail. Processes in the same sandbox still reach each other, so a test's own local server works. It reads and writes only what is granted to llmproof's AppContainer: the check's workspace (full access, and it goes with the check), and, read-only, your project, the Python, Node or Go it runs on, and the folders on `PYTHONPATH`. Each is granted the first time by one entry in its permissions, which Windows passes on to every file inside; a big folder takes a while, once. The folders granted are listed in `%LOCALAPPDATA%\llmproof\isolate-grants.txt`, and `llmproof clean` takes each entry back and removes the AppContainer's profile. Node is told to keep the paths it loads as given (`--preserve-symlinks`), since resolving them reads each folder from the drive's root down, and the root is not the AppContainer's to read.
- **Both:** the code gets an empty home folder of its own in the workspace (`HOME`, and on Windows `USERPROFILE`, `APPDATA` and `LOCALAPPDATA`), and Go's build cache goes there too; your Go module cache is read where it is. A test that needs the network, a server on your machine, or a file in your home folder (git's settings, say) fails the same way on both versions, so llmproof reports it as failing before the change.
- **What it leaves to you:** the code can still read your project, its `.git` folder included, and what it prints can reach the report, cut to length and redacted. The sandbox is only as strong as the system's: a flaw in the kernel, in bubblewrap or in Windows can let code out.

**A verdict is only as honest as the tests it runs.** A change that also edits its own tests, `conftest.py` or pytest settings can make planted bugs look caught. Review those edits as closely as the code. llmproof's checks of the change itself (old against new behaviour) don't depend on them.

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
- **The check step's outputs** (`verdict`, `findings`) come from a job that ran the pull request's code. Don't paste them into a script in a job that can write.
- **Every third-party action** in this repository's workflows is pinned to a full commit, with its version in a comment for Dependabot. A test enforces it.
- **The comment job** only edits a comment its own token posted (`github-actions[bot]`).
- `llmproof mcp` only checks folders inside the project it was started in. It refuses test arguments that look like command-line options. Each reply holds 1 MB at most, and begins by saying that the project's text in it is data, not instructions.

## The real-repository benchmark

`.github/workflows/real-repos.yml` measures llmproof on other people's repositories, so it runs strangers' code: their setup scripts and their tests. It runs only when started by hand.

- **Only the first job can read this repository,** and it runs nothing but llmproof's own code. It builds llmproof and records the SHA-256 of every file it hands on.
- **Each repository runs on its own throwaway machine,** with a token that has no permissions and no secrets. The job checks llmproof's files against those hashes before it installs them.
- **No workflow in this repository uses a cache,** so a malicious repository has none to poison for a later release.
- **The summary reads what those jobs hand back as data.** Every field is type-checked, cut to length and escaped.
- `tests/test_security.py` enforces each of these rules.

llmproof makes no network calls of its own, and it stores no secrets.
