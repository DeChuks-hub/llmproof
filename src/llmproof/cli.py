"""Command line interface: llmproof check | review | demo | mcp | hook."""

from __future__ import annotations

import argparse
import dataclasses
import io
import json
import os
import secrets
import signal
import stat
import sys
from pathlib import Path

from . import __version__, report, sandbox
from .engine import Options, Result, check
from .errors import EXIT_INTERRUPTED, EXIT_OK, EXIT_PROOF, EXIT_STOPPED


def _one_or_more(text: str) -> int:
    """An option's value: a whole number from 1 up."""
    if not (text.isascii() and text.isdigit() and int(text)):
        raise argparse.ArgumentTypeError(f"must be a whole number, 1 or more, not {text!r}")
    return int(text)


def _max_findings(p: argparse.ArgumentParser) -> None:
    p.add_argument("--max-findings", type=_one_or_more, default=20, metavar="N",
                   help="most findings to prove in one run, in each language; a note names the functions that have more, and "
                        "in Python the next run on the same code goes on with them (default: 20)")


def _check_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("path", nargs="?", default=".", help="the repository (default: the current folder)")
    p.add_argument("--base", help="commit, branch or tag to compare with (default: HEAD when you have uncommitted "
                                  "changes, otherwise the point where your branch left main)")
    p.add_argument("--intent", help="what the change was meant to do; a behaviour change in a function it names "
                                    "is listed but not counted (commit messages and PR text are read too)")
    p.add_argument("--strict", action="store_true", help="count every behaviour change, even ones the intent names or "
                   "that only end a crash")
    out = p.add_mutually_exclusive_group()
    out.add_argument("--json", action="store_true", help="print the result as JSON (a fix packet per finding)")
    out.add_argument("--markdown", action="store_true", help="print the result as Markdown, for a pull request")
    p.add_argument("--json-out", metavar="FILE", help="also write the JSON result to FILE")
    p.add_argument("--markdown-out", metavar="FILE", help="also write the Markdown result to FILE")
    p.add_argument("--sarif-out", metavar="FILE", help="also write the findings as SARIF to FILE, for GitHub code "
                                                       "scanning")
    p.add_argument("--outputs", metavar="FILE", help="append verdict=... and findings=N lines to FILE "
                                                     "(GitHub Actions: $GITHUB_OUTPUT)")
    p.add_argument("--no-mutants", action="store_true", help="do not plant bugs: faster, but no findings about "
                                                             "how strong your tests are (they still run once, for "
                                                             "any the change breaks)")
    p.add_argument("--tests", nargs="+", default=[], metavar="PATH",
                   help="test files or folders to run (default: your whole suite)")
    p.add_argument("--examples", type=int, default=200, help="inputs to try per function (default: 200)")
    p.add_argument("--max-mutants", type=int, default=40, help="most bugs to plant (default: 40)")
    p.add_argument("--jobs", type=int, default=0, help="test processes to run at once: planted bugs, the runs that "
                                                       "confirm a proof, your other test files (default: half "
                                                       "your CPU cores, at most 4)")
    p.add_argument("--python", help="the Python that runs your tests (default: the active virtualenv, ./.venv, "
                                    "or the one running llmproof)")
    p.add_argument("--keep-env", action="append", default=[], metavar="NAME",
                   help="let a secret-looking environment variable through to your code (repeat for more)")
    p.add_argument("--out", default=".llmproof", help="folder for the test files it writes (default: .llmproof)")
    p.add_argument("--seed", type=int, default=1234, help="seed for the random inputs (default: 1234)")
    p.add_argument("--timeout", type=float, default=2.0, help="seconds allowed for one call (default: 2)")
    p.add_argument("--suite-timeout", type=float, default=600.0,
                   help="seconds allowed for one run of your test suite (default: 600)")
    p.add_argument("--max-functions", type=int, default=40,
                   help="most changed functions to check in one run; the next run on the same code checks the "
                        "next ones (default: 40)")
    _max_findings(p)
    p.add_argument("--fresh", action="store_true",
                   help="check every changed function again, instead of picking up where the last run on the "
                        "same code stopped")
    p.add_argument("--no-shrink", action="store_true", help="keep breaking inputs as found, without shrinking them")
    p.add_argument("--go", help="the Go that builds and runs your Go packages (default: go on PATH)")
    p.add_argument("--node", help="the Node (22.18 or later) that runs your JavaScript and TypeScript "
                                  "(default: node on PATH)")
    p.add_argument("--search", type=float, default=5.0, metavar="SECONDS",
                   help="for each changed function, seconds to search for inputs that run the changed lines its "
                        "first inputs didn't, by nudging inputs that ran it (default: 5; 0: no search)")
    p.add_argument("--test-calls", type=int, default=30, metavar="N",
                   help="of the calls your tests make to each changed function, how many different ones llmproof "
                        "records as they run and runs as inputs of its own, on both versions (default: 30; 0: none)")
    p.add_argument("--related-tests", type=int, default=25, metavar="N",
                   help="when only some of your tests run (--tests), how many of your other test files, those likeliest "
                        "to use the changed code, llmproof also runs for tests your change breaks there "
                        "(default: 25; 0: none)")
    p.add_argument("--deep", action="store_true",
                   help="let CrossHair search for the inputs that reach each path of the changed functions "
                        "(needs pip install crosshair-tool where your tests run; slower)")
    p.add_argument("--min-score", type=float, metavar="PERCENT",
                   help="fail when your tests catch fewer than PERCENT of the planted bugs that change a result "
                        "(the mutation score of the changed lines); review fails on this too")
    p.add_argument("--budget", type=float, default=0, metavar="SECONDS",
                   help="keep searching until SECONDS have passed or --max-findings proofs are found, then report (default: no limit)")
    p.add_argument("--memory", type=int, default=0, metavar="MB",
                   help="most memory the process calling your functions may use (default: half this machine's, "
                        "at least 2048)")
    p.add_argument("--task-checks", metavar="AGENT",
                   help="have your own signed-in agent write tests from the intent, without seeing the change, and "
                        "run each twice on both versions: claude (Claude Code, run with no tools), or a command that "
                        "reads a prompt on stdin and prints a Python test file. Reported apart from the proofs")
    p.add_argument("--count-task-checks", action="store_true",
                   help="a task check that fails on your change makes the verdict PROVEN")
    p.add_argument("--task-checks-timeout", type=float, default=300.0, metavar="SECONDS",
                   help="how long the agent has to answer (default: 300)")
    p.add_argument("--task-examples", action="store_true",
                   help="run the example the intent shows (a >>> or In [1]: transcript) twice on each version, with "
                        "the guard task checks have, and say which lines give what it shows. Reported apart from the "
                        "proofs, never counted")
    p.add_argument("--isolate", action="store_true",
                   help="run your code in the system's sandbox: no network at all, writes only in llmproof's "
                        "temporary folder, and your home folder out of its reach (Linux: needs bubblewrap; Windows: an "
                        "AppContainer; not on macOS yet)")
    p.add_argument("--keep", action="store_true", help="keep the temporary working folder, for debugging")
    p.add_argument("--quiet", action="store_true", help="no progress messages")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="llmproof",
        description="Proof, not opinions, for AI-written code. Every finding is a failing test you can run.")
    parser.add_argument("--version", action="version", version=f"llmproof {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    _check_options(sub.add_parser(
        "check", help="check the functions changed in a git repository (for authors and agents)",
        description="Check the Python functions your change touched. Exit code 0: HELD, no proof of a bug found. "
                    "1: PROVEN, at least one failing test. 2: STOPPED, the check could not run."))
    _check_options(sub.add_parser(
        "review", help="the same check, advisory: for maintainers and CI comments",
        description="The same check as 'llmproof check', for reviewing someone else's change. It exits 0 whatever "
                    "it finds (2 only if it could not run), so a pull request is commented on, not blocked."))

    w = sub.add_parser("watch", help="check again every time you save a Python file",
                       description="Re-run the check whenever a Python file in the repository changes. Planted "
                                   "bugs and your own tests are off unless you pass --mutants, so each check takes "
                                   "seconds.")
    w.add_argument("path", nargs="?", default=".", help="the repository (default: the current folder)")
    w.add_argument("--mutants", action="store_true", help="run your tests and plant bugs too (slower)")
    w.add_argument("--intent", help="what you are changing, as for check")
    w.add_argument("--examples", type=int, default=120, help="inputs to try per function (default: 120)")
    _max_findings(w)
    w.add_argument("--budget", type=float, default=0, metavar="SECONDS",
                   help="keep searching until SECONDS have passed or --max-findings proofs are found, then report (default: no limit)")

    k = sub.add_parser("keep", help="move the proofs that pass on your code into your test suite",
                       description="Copy the tests worth keeping (they catch a bug your tests missed, or pin a "
                                   "change you asked for) from .llmproof/findings into your tests.")
    k.add_argument("path", nargs="?", default=".", help="the repository (default: the current folder)")
    k.add_argument("--to", default="tests/llmproof", help="where to put them (default: tests/llmproof)")
    k.add_argument("--dry-run", action="store_true", help="say what would be copied, and copy nothing")

    rp = sub.add_parser("replay", help="run earlier findings' tests again: which bugs are still there",
                        description="Run the tests of earlier findings again, against your code as it is now, "
                                    "and say which still fail (the bug is still there) and which pass now.")
    rp.add_argument("which", nargs="*", help="findings to replay, by test name, function or id (default: all)")
    rp.add_argument("--path", default=".", help="the repository (default: the current folder)")
    rp.add_argument("--python", help="the Python that runs your tests (default: as for check)")
    rp.add_argument("--json", action="store_true", help="print the results as JSON")

    b = sub.add_parser("browse", help="page through the last check's findings, one at a time",
                       description="Show the last check's findings one at a time: read each one's test, run it, "
                                   "or move on. Without a terminal, print them all.")
    b.add_argument("path", nargs="?", default=".", help="the repository (default: the current folder)")
    b.add_argument("--python", help="the Python that runs your tests (default: as for check)")

    g = sub.add_parser("badge", help="Markdown for a \"proof-checked\" badge in your README")
    g.add_argument("path", nargs="?", default=".", help="the repository (default: the current folder)")
    g.add_argument("--stats", action="store_true",
                   help="say what llmproof caught here in the last 7 days (a snapshot: run it again to update)")

    s = sub.add_parser("stats", help="what llmproof caught lately, and how much of it is fixed")
    s.add_argument("path", nargs="?", default=".", help="the repository (default: the current folder)")
    s.add_argument("--days", type=float, default=7, help="how far back to look (default: 7)")

    r = sub.add_parser("render", help="turn a saved JSON result into a pull-request comment",
                       description="Render a result written by --json-out as the Markdown comment llmproof posts on "
                                   "pull requests. The file is treated as untrusted: every value is cut to length "
                                   "and written inside code spans.")
    r.add_argument("report", help="a JSON file written by --json-out")
    r.add_argument("--text", action="store_true", help="plain text instead of Markdown")
    r.add_argument("--sarif", action="store_true", help="SARIF for GitHub code scanning instead of Markdown")

    c = sub.add_parser("clean", help="remove the temporary folders that killed or crashed runs left behind",
                       description="Remove llmproof-* folders in the temporary folder that no run is using: only "
                                   "this user's, untouched for --older-than hours, and never by following a link. "
                                   "Each check also removes a few of them by itself.")
    c.add_argument("--older-than", type=float, default=24, metavar="HOURS", help="leave younger folders (default: 24)")

    d = sub.add_parser("demo", help="run llmproof on a small bundled project with AI-style bugs (no API key)")
    d.add_argument("--json", action="store_true", help="print the result as JSON")

    m = sub.add_parser("mcp", help="serve llmproof to coding agents over the Model Context Protocol (stdio)",
                       description="Model Context Protocol server on stdio. Claude Code: "
                                   "claude mcp add llmproof -- llmproof mcp")
    m.add_argument("--root", help="the project the server may check (default: the current folder)")
    m.add_argument("--isolate", action="store_true",
                   help="run every check's code in the system's sandbox, whatever the agent asks (see check --isolate)")

    from .install import AGENTS
    i = sub.add_parser("install", help="connect llmproof to a coding agent in this project",
                       description="Add llmproof to a coding agent's settings in this project: its MCP server for "
                                   "every agent, plus the Stop hook for Claude Code and the test command for aider. "
                                   "Existing settings are kept.")
    i.add_argument("agent", choices=AGENTS, help="the agent: " + ", ".join(AGENTS))
    i.add_argument("--path", default=".", help="the project folder (default: the current folder)")
    i.add_argument("--dry-run", action="store_true", help="say what would change, and change nothing")
    u = sub.add_parser("uninstall", help="take llmproof out of a coding agent's settings in this project",
                       description="Take out of an agent's settings in this project what `llmproof install` put in, "
                                   "and nothing else.")
    u.add_argument("agent", choices=AGENTS, help="the agent: " + ", ".join(AGENTS))
    u.add_argument("--path", default=".", help="the project folder (default: the current folder)")
    u.add_argument("--dry-run", action="store_true", help="say what would change, and change nothing")

    h = sub.add_parser("hook", help="Claude Code Stop hook: keep the agent working while llmproof has proof",
                       description="Reads Claude Code's hook event on stdin. Exit code 2 (with the findings on "
                                   "stderr) tells Claude Code not to stop yet; 0 lets it stop.")
    h.add_argument("--no-mutants", action="store_true", help="do not plant bugs (faster)")
    h.add_argument("--tests", nargs="+", default=[], metavar="PATH", help="test files or folders to run")
    h.add_argument("--examples", type=int, default=150, help="inputs to try per function (default: 150)")
    h.add_argument("--max-mutants", type=int, default=20, help="most bugs to plant (default: 20)")
    h.add_argument("--budget", type=float, default=10, metavar="SECONDS",
                   help="let the agent stop after SECONDS at most (default: 10) while the check goes on in the "
                        "background; what it proves later comes back through --wake, or when the agent next stops. "
                        "0: the agent waits for the whole check")
    h.add_argument("--wake", action="store_true",
                   help="the background entry (Claude Code's asyncRewake): wake the agent with proof the hook could "
                        "not wait for")
    h.add_argument("--isolate", action="store_true",
                   help="run the code in the system's sandbox, here and in the background (see check --isolate)")
    h.add_argument("--job", metavar="SPEC", help=argparse.SUPPRESS)  # the check the hook runs in the background
    return parser


def _progress(quiet: bool):
    def say(message: str) -> None:
        if not quiet:
            sys.stderr.write(f"llmproof: {report.plain(message)}\n")
            sys.stderr.flush()
    return say


def _to_actions_log() -> bool:
    """Whether stdout is GitHub Actions' log, which runs workflow commands, rather than a file it was sent to."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return False
    try:
        return not stat.S_ISREG(os.fstat(sys.stdout.fileno()).st_mode)  # > comment.md is a file, not the log
    except (OSError, ValueError, AttributeError):
        return True


def _show(text: str) -> None:
    """Print a report. In GitHub Actions' log, the project's text in it can't run workflow commands (a line
    that starts with ::): they stop before it and resume after it, with a token no one can guess."""
    if _to_actions_log():
        token = secrets.token_hex(16)
        text = f"::stop-commands::{token}\n{text.rstrip(chr(10))}\n::{token}::\n"
    sys.stdout.write(text)


def _emit(result: Result, args) -> None:
    if getattr(args, "json_out", None):
        Path(args.json_out).write_text(json.dumps(report.to_json(result), indent=2), encoding="utf-8")
    if getattr(args, "markdown_out", None):
        Path(args.markdown_out).write_text(report.markdown(result), encoding="utf-8")
    if getattr(args, "sarif_out", None):
        Path(args.sarif_out).write_text(json.dumps(report.sarif(result), indent=2), encoding="utf-8")
    if getattr(args, "outputs", None):
        with open(args.outputs, "a", encoding="utf-8") as fh:
            fh.write(f"verdict={result.verdict}\nfindings={len(result.findings)}\n")
    if args.json:
        print(json.dumps(report.to_json(result), indent=2))
    elif getattr(args, "markdown", False):
        _show(report.markdown(result))
    else:
        _show(report.text(result))


def _options(args) -> Options:
    return Options(path=args.path, base=args.base, intent=args.intent, strict=args.strict, examples=args.examples,
                   seed=args.seed, call_timeout=args.timeout, mutants=not args.no_mutants,
                   max_mutants=args.max_mutants, tests=args.tests, suite_timeout=args.suite_timeout,
                   python=args.python, jobs=args.jobs, out=args.out, max_functions=args.max_functions,
                   keep_workspace=args.keep, keep_env=args.keep_env, shrink=not args.no_shrink,
                   memory_mb=args.memory, node=args.node, go=args.go, budget=args.budget, fresh=args.fresh,
                   deep=args.deep, task_checks=args.task_checks, count_task_checks=args.count_task_checks,
                   task_checks_timeout=args.task_checks_timeout, task_examples=args.task_examples,
                   isolate=args.isolate, search=args.search, test_calls=args.test_calls,
                   related_tests=args.related_tests, max_findings=args.max_findings)


def main(argv=None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if getattr(args, "count_task_checks", False) and not getattr(args, "task_checks", None):
        parser.error("--count-task-checks needs --task-checks AGENT: there are no task checks to count")
    if args.command is None:
        parser.print_help()
        return EXIT_OK
    if args.command == "demo":
        from . import demo
        result = demo.run(_progress(args.json))
        if result is None:
            return EXIT_STOPPED
        _emit(result, args)
        return EXIT_STOPPED if result.stopped else EXIT_PROOF if result.findings else EXIT_OK
    if args.command == "mcp":
        from . import mcp
        return mcp.run_stdio(args.root, isolate=args.isolate)
    if args.command == "clean":
        removed = sandbox.sweep(older_than=max(0.0, args.older_than) * 3600)
        print(f"removed {len(removed)} folder{'' if len(removed) == 1 else 's'} that earlier runs left behind")
        if sys.platform == "win32":  # only on windows: what --isolate let its AppContainer read
            from . import isolate
            taken = isolate.forget()  # only on windows
            if taken:  # only on windows
                print(f"took back the sandbox's access to {len(taken)} folder{'' if len(taken) == 1 else 's'}")
        return EXIT_OK
    if args.command == "badge" and not args.stats:
        from .history import badge
        print(badge())
        return EXIT_OK
    if args.command in ("watch", "keep", "stats", "replay", "browse", "badge"):
        from . import gitdiff
        try:
            root = gitdiff.repo_root(Path(args.path).resolve())
        except gitdiff.GitError as exc:
            sys.stderr.write(f"llmproof: {exc}\n")
            return EXIT_STOPPED
        if args.command == "browse":
            from .browse import browse
            return browse(root, python=args.python)
        if args.command == "badge":
            from .history import badge
            print(badge(root))
            return EXIT_OK
        if args.command == "replay":
            from . import replay
            results, problem = replay.replay(root, args.which, python=args.python)
            if problem:
                sys.stderr.write(f"llmproof: {problem}\n")
                return EXIT_STOPPED
            if args.json:
                print(json.dumps([dataclasses.asdict(r) for r in results], indent=2))
            else:
                sys.stdout.write(replay.text(results))
            return EXIT_PROOF if any(r.status == "still fails" for r in results) else EXIT_OK
        if args.command == "watch":
            from .watch import watch
            try:
                return watch(Options(path=str(root), intent=args.intent, mutants=args.mutants, own_tests=args.mutants,
                                     examples=args.examples, budget=args.budget, max_findings=args.max_findings))
            except KeyboardInterrupt:
                return EXIT_OK
        if args.command == "keep":
            from .keep import keep
            written = keep(root, dest=args.to, dry_run=args.dry_run)
            for path in written:
                print(f"{'would copy' if args.dry_run else 'copied'} {path.relative_to(root).as_posix()}")
            print("Nothing to keep: no finding's test passes on your code." if not written else
                  "Run your tests: these now guard against the bugs llmproof planted.")
            return EXIT_OK
        from .history import summary
        print(summary(root, days=args.days))
        return EXIT_OK
    if args.command == "render":
        try:
            result = report.from_json(json.loads(Path(args.report).read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
            sys.stderr.write(f"llmproof: cannot read {args.report} as an llmproof result: {exc}\n")
            return EXIT_STOPPED
        if args.sarif:
            print(json.dumps(report.sarif(result), indent=2))
        else:
            _show(report.text(result) if args.text else report.comment(result))
        return EXIT_OK
    if args.command in ("install", "uninstall"):
        from . import install
        act = install.install if args.command == "install" else install.uninstall
        try:
            files, next_step = act(args.agent, Path(args.path), dry_run=args.dry_run)
        except (install.InstallError, OSError) as exc:  # a file that can't be written: say so, change nothing
            sys.stderr.write(f"llmproof: {exc}\n")
            return EXIT_STOPPED
        for path in files:
            print(f"{'would update' if args.dry_run else 'updated'} {path}")
        print(next_step)
        return EXIT_OK
    if args.command == "hook":
        from . import hook
        if args.job:
            return hook.background_job(args.job)
        if args.wake:
            return hook.wake(sys.stdin.read())
        return hook.run(sys.stdin.read(), Options(mutants=not args.no_mutants, tests=args.tests,
                                                  examples=args.examples, max_mutants=args.max_mutants,
                                                  budget=args.budget, isolate=args.isolate))
    result = check(_options(args), say=_progress(args.quiet or args.json or args.markdown))
    gate = score_gate(result, args.min_score)
    if gate:
        result.notes.append(gate)
    _emit(result, args)
    if result.stopped:
        return EXIT_STOPPED
    if gate:
        return EXIT_PROOF  # you asked for a gate: it fails even an advisory review
    if args.command == "review":
        return EXIT_OK  # advisory: a reviewer's job is commented on, never failed, by what it finds
    return EXIT_PROOF if result.verdict == "proven" else EXIT_OK


def score_gate(result: Result, minimum: float | None) -> str | None:
    """Why the mutation score of the changed lines fails ``--min-score`` (None: it passes, or there's
    no score: no planted bug changed a result)."""
    s = result.stats
    tried = s.killed + s.survived
    if minimum is None or result.stopped or not tried or 100 * s.killed / tried >= minimum:
        return None
    return (f"mutation score {100 * s.killed / tried:.0f}% is below --min-score {minimum:g}%: your tests caught "
            f"{s.killed} of the {tried} planted bugs that changed a result")


def _stop_runs_on(*signals) -> None:
    """Ctrl+C (or a stop from CI or the agent) first stops every process llmproof started, then stops llmproof:
    a run waiting on a test that hangs would otherwise hold the exit, and leave it running."""
    def stop(signum, frame):
        sandbox.stop_all()
        raise KeyboardInterrupt

    for sig in signals:
        if sig is not None:
            signal.signal(sig, stop)
    if os.name == "nt":  # only on windows
        _stop_runs_on_console_events()


_console_handlers: list = []  # kept alive, since Windows calls them


def _stop_runs_on_console_events() -> None:  # only on windows
    """Windows calls a console's Ctrl+C and Ctrl+Break handlers at once, on a thread of their own. Python's
    handler waits for the main thread, which may be waiting on a run that won't end for minutes: so stop
    every run there and then, and let Python's handler stop llmproof once the wait is over."""
    if sys.platform != "win32":
        return  # only on posix
    import ctypes
    from ctypes import wintypes

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
    def handler(event):
        if event in (0, 1, 2):  # Ctrl+C, Ctrl+Break, the console closing
            sandbox.stop_all()
        return False  # on to the next handler: Python's, which raises KeyboardInterrupt

    if ctypes.WinDLL("kernel32").SetConsoleCtrlHandler(handler, True):
        _console_handlers.append(handler)


def entry() -> None:
    """Console-script entry point."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):  # a console that cannot show a character gets '?' instead
            try:
                stream.reconfigure(errors="replace")
            except ValueError:
                pass
    _stop_runs_on(signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGBREAK", None))
    try:
        code = main()
    except KeyboardInterrupt:
        sys.stderr.write("llmproof: stopped\n")
        code = EXIT_INTERRUPTED
    sys.exit(code)


if __name__ == "__main__":  # pragma: no cover
    entry()
