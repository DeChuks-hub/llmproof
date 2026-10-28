"""``llmproof hook``: a Claude Code Stop hook. The agent cannot say "done" while llmproof holds proof.

Add it to .claude/settings.json:

    {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "llmproof hook"}]}]}}

When Claude Code is about to finish, the hook checks the change. If it finds
proof of a bug, it exits with code 2 and writes the findings to stderr, which
Claude Code hands back to the agent to fix. If the agent is already continuing
because of this hook and the findings have not changed, the hook lets it stop,
so a bug the agent cannot fix never traps it in a loop.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from . import intent as intent_mod
from . import report
from .engine import Options, Result, check

BLOCK = 2  # Claude Code's exit code for "do not stop yet; here is why"


def _fingerprint(result: Result) -> str:
    keys = sorted(f"{f.kind}|{f.function}|{f.call}" for f in result.findings)
    return hashlib.sha256("\n".join(keys).encode("utf-8")).hexdigest()


def _message(result: Result) -> str:
    lines = [f"llmproof found {len(result.findings)} proof(s) that this change has a bug or untested behaviour. "
             "Each is a test file you can run:", ""]
    for f in result.findings:
        facts = "; ".join(f"{label}: {value}" for label, value in f.facts[:4])
        lines += [f"- {f.title} in {f.function} ({f.file}:{f.line}). {facts}", f"  run: {f.command}"]
    lines += ["", "Fix the code until these tests pass (for 'Behaviour changed' you meant, delete that test instead), "
                  "add the 'catches the bug' tests to the test suite, then finish again."]
    return "\n".join(lines)


def run(stdin_text: str, options: Options) -> int:
    try:
        event = json.loads(stdin_text) if stdin_text.strip() else {}
    except ValueError:
        event = {}
    if isinstance(event, dict):
        if event.get("cwd"):
            options.path = event["cwd"]
        if not options.intent:  # what the person asked the agent to do: changes it names were asked for
            options.intent = intent_mod.last_prompt(event.get("transcript_path")) or None
    result = check(options)
    if result.stopped or not result.findings:
        return 0
    state = Path(options.path).resolve() / options.out / "hook-state.json"
    fingerprint = _fingerprint(result)
    try:
        previous = json.loads(state.read_text(encoding="utf-8")).get("fingerprint")
    except (OSError, ValueError, AttributeError):
        previous = None
    if isinstance(event, dict) and event.get("stop_hook_active") and previous == fingerprint:
        sys.stderr.write("llmproof: the same proofs remain after a retry; letting the agent stop.\n"
                         + report.text(result))
        return 0
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"fingerprint": fingerprint}), encoding="utf-8")
    sys.stderr.write(_message(result) + "\n")
    return BLOCK
