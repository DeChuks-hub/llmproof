"""Command line interface: llmproof check | demo."""

from __future__ import annotations

import argparse
import json
import sys

from . import __version__, report
from .engine import Options, check
from .errors import EXIT_INTERRUPTED, EXIT_OK, EXIT_PROOF, EXIT_STOPPED


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="llmproof",
        description="Proof, not opinions, for AI-written code. Every finding is a failing test you can run.")
    parser.add_argument("--version", action="version", version=f"llmproof {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    c = sub.add_parser("check", help="check the functions changed in a git repository",
                       description="Check the Python functions your change touched. Exit code 0: no proof of a bug "
                                   "found. 1: at least one proof (a failing test). 2: the check could not run.")
    c.add_argument("path", nargs="?", default=".", help="the repository (default: the current folder)")
    c.add_argument("--base", help="commit, branch or tag to compare with (default: HEAD when you have uncommitted "
                                  "changes, otherwise the point where your branch left main)")
    c.add_argument("--json", action="store_true", help="print the result as JSON")
    c.add_argument("--no-mutants", action="store_true", help="do not plant bugs: faster, but no findings about "
                                                             "how strong your tests are")
    c.add_argument("--tests", nargs="+", default=[], metavar="PATH",
                   help="test files or folders to run (default: your whole suite)")
    c.add_argument("--examples", type=int, default=200, help="inputs to try per function (default: 200)")
    c.add_argument("--max-mutants", type=int, default=40, help="most bugs to plant (default: 40)")
    c.add_argument("--jobs", type=int, default=1, help="planted bugs to test at the same time (default: 1)")
    c.add_argument("--python", help="the Python that runs your tests (default: the active virtualenv, ./.venv, "
                                    "or the one running llmproof)")
    c.add_argument("--out", default=".llmproof", help="folder for the test files it writes (default: .llmproof)")
    c.add_argument("--seed", type=int, default=1234, help="seed for the random inputs (default: 1234)")
    c.add_argument("--timeout", type=float, default=2.0, help="seconds allowed for one call (default: 2)")
    c.add_argument("--suite-timeout", type=float, default=600.0,
                   help="seconds allowed for one run of your test suite (default: 600)")
    c.add_argument("--max-functions", type=int, default=40, help="most changed functions to check (default: 40)")
    c.add_argument("--keep", action="store_true", help="keep the temporary working folder, for debugging")
    c.add_argument("--quiet", action="store_true", help="no progress messages")

    d = sub.add_parser("demo", help="run llmproof on a small bundled project with AI-style bugs (no API key)")
    d.add_argument("--json", action="store_true", help="print the result as JSON")

    m = sub.add_parser("mcp", help="serve llmproof to coding agents over the Model Context Protocol (stdio)",
                       description="Model Context Protocol server on stdio. Claude Code: "
                                   "claude mcp add llmproof -- llmproof mcp")
    m.add_argument("--root", help="the project the server may check (default: the current folder)")

    h = sub.add_parser("hook", help="Claude Code Stop hook: keep the agent working while llmproof has proof",
                       description="Reads Claude Code's hook event on stdin. Exit code 2 (with the findings on "
                                   "stderr) tells Claude Code not to stop yet; 0 lets it stop.")
    h.add_argument("--no-mutants", action="store_true", help="do not plant bugs (faster)")
    h.add_argument("--tests", nargs="+", default=[], metavar="PATH", help="test files or folders to run")
    h.add_argument("--examples", type=int, default=150, help="inputs to try per function (default: 150)")
    h.add_argument("--max-mutants", type=int, default=20, help="most bugs to plant (default: 20)")
    return parser


def _progress(quiet: bool):
    def say(message: str) -> None:
        if not quiet:
            sys.stderr.write(f"llmproof: {message}\n")
            sys.stderr.flush()
    return say


def _finish(result, as_json: bool) -> int:
    if as_json:
        print(json.dumps(report.to_json(result), indent=2))
    else:
        sys.stdout.write(report.text(result))
    if result.stopped:
        return EXIT_STOPPED
    return EXIT_PROOF if result.findings else EXIT_OK


def main(argv=None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return EXIT_OK
    if args.command == "demo":
        from . import demo
        result = demo.run(_progress(args.json))
        return EXIT_STOPPED if result is None else _finish(result, args.json)
    if args.command == "mcp":
        from . import mcp
        return mcp.run_stdio(args.root)
    if args.command == "hook":
        from . import hook
        return hook.run(sys.stdin.read(), Options(mutants=not args.no_mutants, tests=args.tests,
                                                  examples=args.examples, max_mutants=args.max_mutants))
    options = Options(path=args.path, base=args.base, examples=args.examples, seed=args.seed,
                      call_timeout=args.timeout, mutants=not args.no_mutants, max_mutants=args.max_mutants,
                      tests=args.tests, suite_timeout=args.suite_timeout, python=args.python, jobs=args.jobs,
                      out=args.out, max_functions=args.max_functions, keep_workspace=args.keep)
    return _finish(check(options, say=_progress(args.quiet or args.json)), args.json)


def entry() -> None:
    """Console-script entry point."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # a console that cannot show a character gets '?' instead
        except (AttributeError, ValueError):
            pass
    try:
        code = main()
    except KeyboardInterrupt:
        sys.stderr.write("llmproof: stopped\n")
        code = EXIT_INTERRUPTED
    sys.exit(code)


if __name__ == "__main__":  # pragma: no cover
    entry()
