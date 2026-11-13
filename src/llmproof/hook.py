"""``llmproof hook``: a Claude Code Stop hook. The agent cannot say "done" while llmproof holds proof.

Add it to .claude/settings.json:

    {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "llmproof hook"}]}]}}

When Claude Code is about to finish, the hook checks the change. If it finds
proof of a bug, it exits with code 2 and writes the findings to stderr, which
Claude Code hands back to the agent to fix. If the agent is already continuing
because of this hook and the findings have not changed, the hook lets it stop,
so a bug the agent cannot fix never traps it in a loop. Nor do proofs that change
on every retry: after three times in a row, the hook lets the agent stop.

LLMPROOF_HOOK=off (in the environment, or in Claude Code's settings under "env")
switches the hook off: it lets the agent stop without checking anything.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

from . import intent as intent_mod
from . import report, sandbox
from .engine import Options, Result, check
from .history import fingerprint

BLOCK = 2  # Claude Code's exit code for "do not stop yet; here is why"
MAX_BLOCKS = 3  # times in a row the hook sends the agent back before it lets it stop anyway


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


def score(caught: int, still: int) -> str:
    """The session's score, for the person: "llmproof caught 3 bugs in this session; the agent fixed all 3."."""
    proofs = f"{caught} {'bug' if caught == 1 else 'bugs'}"
    if not still:
        return f"llmproof caught {proofs} in this session; the agent fixed {'it' if caught == 1 else f'all {caught}'}."
    return (f"llmproof caught {proofs} in this session; the agent fixed {caught - still}, and {still} still "
            f"fail{'s' if still == 1 else ''}.")


def _finish(caught: int, still: int) -> int:
    """Let the agent stop, telling the person what llmproof caught along the way (if anything)."""
    if caught:
        sys.stdout.write(json.dumps({"systemMessage": score(caught, still)}) + "\n")
    return 0


def run(stdin_text: str, options: Options) -> int:
    if os.environ.get("LLMPROOF_HOOK", "").strip().lower() in ("off", "0", "false", "no"):
        return 0
    try:
        event = json.loads(stdin_text) if stdin_text.strip() else {}
    except ValueError:
        event = {}
    if not isinstance(event, dict):
        event = {}
    if event.get("cwd"):
        options.path = event["cwd"]
    if not options.intent:  # what the person asked the agent to do: changes it names were asked for
        options.intent = intent_mod.last_prompt(event.get("transcript_path")) or None
    result = check(options)
    root = Path(options.path).resolve()
    state_file = root / options.out / "hook-state.json"
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
        state = state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        state = {}
    session = event.get("session_id") if isinstance(event.get("session_id"), str) else None
    same_session = state.get("session") == session
    caught = set(state.get("caught") or []) if session and same_session else set()
    now = {fingerprint(f) for f in result.findings} if not result.stopped else set()
    caught |= now
    fingerprints = _fingerprint(result)
    previous = state.get("fingerprint")
    # a stop the agent makes while it is still working because of this hook; a new request starts the count again
    sent_back = int(state.get("blocks") or 0) if same_session and event.get("stop_hook_active") else 0
    answer: str | int | None  # nothing, why the agent may stop anyway, or BLOCK: keep the agent working
    if result.stopped or not result.findings:
        answer = None
    elif event.get("stop_hook_active") and previous == fingerprints:
        answer = "llmproof: the same proofs remain after a retry; letting the agent stop.\n"
    elif sent_back >= MAX_BLOCKS:
        answer = f"llmproof: sent the agent back {sent_back} times in a row; letting it stop.\n"
    else:
        answer, sent_back = BLOCK, sent_back + 1
    try:
        sandbox.write_own(sandbox.own_folder(root, options.out) / "hook-state.json",
                          json.dumps({"fingerprint": fingerprints, "session": session, "caught": sorted(caught),
                                      "blocks": sent_back}))
    except OSError:
        pass  # the score is a courtesy; the hook's answer stands
    if answer is None:
        return _finish(len(caught), 0)
    if isinstance(answer, str):  # why the agent may stop anyway
        sys.stderr.write(answer + report.text(result))
        return _finish(len(caught), len(now))
    sys.stderr.write(_message(result) + "\n")
    return BLOCK
