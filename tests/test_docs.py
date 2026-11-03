"""C8: what the README says llmproof does is what it does: its commands, flags and exit codes."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import pytest

from llmproof import cli
from llmproof.errors import EXIT_INTERRUPTED, EXIT_OK, EXIT_PROOF, EXIT_STOPPED

README = Path(__file__).resolve().parents[1] / "README.md"
pytestmark = pytest.mark.skipif(not README.exists(), reason="the source archive has no README to check")


def _code(text: str) -> list[str]:
    """The README's code: fenced blocks, and inline spans outside them."""
    blocks = re.findall(r"```[a-z]*\n(.*?)```", text, re.S)
    spans = re.findall(r"`([^`\n]+)`", re.sub(r"```.*?```", "", text, flags=re.S))
    return blocks + spans


def test_every_command_and_flag_the_readme_names_exists():
    parser = cli._parser()
    commands = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices
    missing, seen = [], set()
    for code in _code(README.read_text(encoding="utf-8")):
        for line in code.splitlines():
            line = line.split(" # ", 1)[0]
            # a command starts a line (or a span, or a quoted command in a settings file); output that
            # mentions llmproof, such as "each a test llmproof ran", doesn't
            for match in re.finditer(r"(?:^|[\"'$>]\s*)llmproof\s+([a-z][a-z-]*)([^|&;\"]*)", line.strip()):
                command, rest = match.groups()
                seen.add(command)
                if command not in commands:
                    missing.append(f"llmproof {command}")
                    continue
                known = set(commands[command]._option_string_actions) | set(parser._option_string_actions)
                missing += [f"llmproof {command} {flag}" for flag in re.findall(r"(?<![\w-])(--?[a-zA-Z][\w-]*)", rest)
                            if flag not in known]
    assert not missing, missing
    assert len(seen) >= 10, seen  # the README's commands were found at all


def test_the_exit_codes_are_the_ones_the_readme_gives():
    text = " ".join(README.read_text(encoding="utf-8").split())
    for code, meaning in ((EXIT_OK, "HELD"), (EXIT_PROOF, "PROVEN"), (EXIT_STOPPED, "STOPPED"),
                          (EXIT_INTERRUPTED, "stopped with Ctrl+C")):
        assert f"`{code}` {meaning}" in text, (code, meaning)


def test_the_readme_says_before_anything_else_what_llmproof_does_not_protect_you_from():
    # D: llmproof runs the code it checks. A reader learns that before installing it, not in the Limits section.
    intro = " ".join(README.read_text(encoding="utf-8").split("\n## ", 1)[0].split())
    for words in ("not a sandbox", "best-effort", "raw sockets", "`ctypes`", "Go's `net.Dial`",
                  "macOS has no memory or process cap", "only in CI"):
        assert words in intro, words
