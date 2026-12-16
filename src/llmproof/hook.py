"""``llmproof hook``: a Claude Code Stop hook. The agent cannot say "done" while llmproof holds proof.

Add it to .claude/settings.json (``llmproof install claude`` does):

    {"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "llmproof hook"},
        {"type": "command", "command": "llmproof hook --wake", "asyncRewake": true}]}]}}

When Claude Code is about to finish, the hook checks the change. If it finds
proof of a bug, it exits with code 2 and writes the findings to stderr, which
Claude Code hands back to the agent to fix. If the agent is already continuing
because of this hook and the findings have not changed, the hook lets it stop,
so a bug the agent cannot fix never traps it in a loop. Nor do proofs that change
on every retry: after three times in a row, the hook lets the agent stop.

The hook never keeps the agent waiting longer than its budget (--budget, 10 s by
default). The check runs in a process of its own, and when it needs longer, the
hook lets the agent stop while the check goes on. What it finds then reaches the
agent the next time it stops on the same code (the session keeps it), or at once
through the second entry, ``llmproof hook --wake``: Claude Code runs that one in
the background, and its exit code 2 wakes the agent with the proof.

LLMPROOF_HOOK=off (in the environment, or in Claude Code's settings under "env")
switches both off: they let the agent stop without checking anything.
"""

from __future__ import annotations

import atexit
import dataclasses
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

from . import gitdiff, report, sandbox
from . import intent as intent_mod
from .engine import Options, Result, check
from .history import fingerprint

BLOCK = 2  # Claude Code's exit code for "do not stop yet; here is why"
MAX_BLOCKS = 3  # times in a row the hook sends the agent back before it lets it stop anyway
RECORD_WAIT = 30.0  # seconds the background entry waits for the hook to name the check of its stop
WAKE_LIMIT = 570.0  # the background entry's own limit: Claude Code ends an asyncRewake hook after 600 s
BACKGROUND_BUDGET = 540.0  # a background check reports what it has by then; the next one goes on from there
KEPT = 10  # background checks remembered in .llmproof/hook/jobs.json
_YOURS = "LLMPROOF_HOOK_PYTHONPATH"  # the hook's PYTHONPATH, for its background check to put back (JSON)
_ID = re.compile(r"[0-9a-f]{16}")
# Options a background check takes from the hook, with their types: what to check and how much, never what it may
# reveal (keep_env stays out) or run besides (extra_mutants). Its budget is BACKGROUND_BUDGET, not the hook's.
_PASSED: dict = {"path": str, "base": (str, type(None)), "intent": (str, type(None)), "strict": bool, "examples": int,
                 "seed": int, "mutants": bool, "max_mutants": int, "tests": list, "python": (str, type(None)),
                 "jobs": int, "out": str, "max_findings": int, "max_functions": int, "session": bool,
                 "isolate": bool}


@dataclasses.dataclass
class Job:
    """A check the hook runs in the background, and its files in .llmproof/hook/."""

    folder: Path
    id: str

    def _file(self, suffix: str) -> Path:
        return self.folder / f"job-{self.id}{suffix}"

    @property
    def spec(self) -> Path:  # what to check, from the hook
        return self._file(".json")

    @property
    def result(self) -> Path:  # what the check found (llmproof's JSON report)
        return self._file(".result.json")

    @property
    def answered(self) -> Path:  # "hook": the hook reported it in time; "wake": it is the background entry's
        return self._file(".answered")

    @property
    def woke(self) -> Path:  # the background entry has reported it
        return self._file(".woke")

    @property
    def stop(self) -> Path:  # a newer check replaced it
        return self._file(".stop")

    @property
    def running(self) -> Path:  # locked while the check runs
        return self._file(".running")


def _fingerprint(result: Result) -> str:
    keys = sorted(f"{f.kind}|{f.function}|{f.call}" for f in result.findings)
    return hashlib.sha256("\n".join(keys).encode("utf-8")).hexdigest()


def _message(result: Result) -> str:
    lines = [f"llmproof found {len(result.findings)} proof(s) that this change has a bug or untested behaviour. "
             "Each is a test file you can run:", ""]
    for f in result.findings:
        facts = "; ".join(f"{label}: {value}" for label, value in f.facts[:4])
        lines += [f"- {f.title} in {f.function} ({f.file}:{f.line}). {facts}", f"  run: {f.command}"]
    lines += ["", "Fix the code until these tests pass (for 'Behaviour changed' you meant, delete that test instead; "
                  "for one of the project's tests that a change you meant breaks, update that test), add the "
                  "'catches the bug' tests to the test suite, then finish again."]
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


def _off() -> bool:
    return os.environ.get("LLMPROOF_HOOK", "").strip().lower() in ("off", "0", "false", "no")


def _event(stdin_text: str) -> dict:
    try:
        event = json.loads(stdin_text) if stdin_text.strip() else {}
    except ValueError:
        event = {}
    return event if isinstance(event, dict) else {}


def _event_id(stdin_text: str) -> str:
    """Which stop this is: the hook and the background entry are handed the same event."""
    return hashlib.sha256(stdin_text.encode("utf-8", "replace")).hexdigest()[:16]


def run(stdin_text: str, options: Options) -> int:
    if _off():
        return 0
    event = _event(stdin_text)
    if event.get("cwd"):
        options.path = event["cwd"]
    if not options.intent:  # what the person asked the agent to do: changes it names were asked for
        options.intent = intent_mod.last_prompt(event.get("transcript_path")) or None
    root = Path(options.path).resolve()
    if options.budget > 0:
        result = _within_budget(options, stdin_text)
        if result is None:  # the check goes on in the background
            sys.stdout.write(json.dumps({"systemMessage": (
                f"llmproof is still checking this change ({options.budget:g}s budget): what it proves comes back to "
                "the agent when the check is done, or the next time it stops.")}) + "\n")
            return 0
    else:
        result = check(options)
    return _answer(root, options, event, result)


def _answer(root: Path, options: Options, event: dict, result: Result, background: bool = False) -> int:
    """What the hook tells Claude Code about a finished check (the background entry too, quietly when it lets the
    agent stop: Claude Code shows nothing of an exit 0 from there)."""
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
    if answer == BLOCK:
        sys.stderr.write(_message(result) + "\n")
        return BLOCK
    if background:
        return 0
    if answer is None:
        return _finish(len(caught), 0)
    sys.stderr.write(str(answer) + report.text(result))  # why the agent may stop anyway
    return _finish(len(caught), len(now))


def _within_budget(options: Options, stdin_text: str) -> Result | None:
    """The check, run in a process of its own: its result if it comes within the budget, else None (the check goes
    on, and what it finds is the background entry's to report)."""
    started = time.monotonic()
    try:
        repo = gitdiff.repo_root(Path(options.path).resolve())
        folder = sandbox.own_folder(repo, options.out) / "hook"
        jobs = _jobs(folder)
        job = Job(folder, secrets.token_hex(8))
        spec = {name: getattr(options, name) for name in _PASSED}
        sandbox.write_own(job.spec, json.dumps(dict(spec, budget=BACKGROUND_BUDGET)))
        if jobs:  # a newer check replaces it: the code it checks has moved on, or this one does the same work
            sandbox.write_own(Job(folder, jobs[-1]["job"]).stop, "")
        _start(job, repo)
        jobs = (jobs + [{"job": job.id, "event": _event_id(stdin_text)}])[-KEPT:]
        _replace(folder / "jobs.json", json.dumps(jobs))
        _tidy(folder, {j["job"] for j in jobs})
    except (gitdiff.GitError, OSError):
        return check(options)  # it says why it can't run, as it would have
    while True:
        result = _read(job.result)
        if result is not None:
            _claim(job, "hook")
            return result
        if time.monotonic() - started >= options.budget:
            _claim(job, "wake")
            return None
        time.sleep(0.1)


def _start(job: Job, repo: Path) -> None:
    """``llmproof hook --job SPEC`` in a process that outlives the hook, below normal priority, its output nowhere
    (Claude Code would otherwise wait for it)."""
    env = dict(os.environ)
    here = str(Path(__file__).resolve().parents[1])  # where this llmproof is imported from
    # Only to import llmproof: the check puts your PYTHONPATH back before it runs anything of yours (_restore)
    env[_YOURS] = json.dumps(env.get("PYTHONPATH"))
    env["PYTHONPATH"] = os.pathsep.join(p for p in (here, env.get("PYTHONPATH")) if p)
    argv = [sys.executable, "-m", "llmproof", "hook", "--job", str(job.spec)]
    if sys.platform == "win32":  # only on windows
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | subprocess.BELOW_NORMAL_PRIORITY_CLASS
        # Out of a job object the hook may run in, which could end it with the hook; a job that doesn't allow
        # that (llmproof's own runs, where nothing a run starts outlives it) keeps it.
        for leave in (subprocess.CREATE_BREAKAWAY_FROM_JOB, 0):
            try:
                _keep(subprocess.Popen(argv, cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, creationflags=flags | leave, close_fds=True))
                return
            except PermissionError:
                if not leave:
                    raise
    else:  # only on posix
        _keep(subprocess.Popen(argv, cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True))


_STARTED: list = []  # the background checks this process started and may not have seen end


def _keep(process) -> None:
    """Hold on to a background check while it runs: Python warns (ResourceWarning) when it lets go of a process
    that still runs, and the check outlives the hook's call. The ones that have ended are let go."""
    _STARTED[:] = [p for p in _STARTED if p.poll() is None]
    if process is not None:
        _STARTED.append(process)


atexit.register(lambda: [p.poll() for p in _STARTED])  # those that ended by then are let go quietly


def _replace(path: Path, text: str) -> None:
    """write_own, again for a moment while another process reads the file: Windows can't replace a file that is
    open (the background entry reads jobs.json while the hook writes it)."""
    for wait in (0.05, 0.1, 0.2, 0.4, 0.0):
        try:
            sandbox.write_own(path, text)
            return
        except PermissionError:
            if not wait:
                raise
            time.sleep(wait)


def _claim(job: Job, who: str) -> None:
    try:
        sandbox.write_own(job.answered, who)
    except OSError:
        pass  # the background entry then waits for it no longer than its limit


def _read(path: Path) -> Result | None:
    """A background check's result, read as untrusted data (report.from_json); None until it is there."""
    try:
        return report.from_json(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return None


def _jobs(folder: Path, unreadable: list | None = None) -> list[dict]:
    """The background checks the hook started, oldest first: [{"job": id, "event": id}]. A list that is there but
    can't be read just now (being replaced) gives ``unreadable``."""
    try:
        data = json.loads((folder / "jobs.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        return [] if unreadable is None else unreadable
    return [{"job": j["job"], "event": j["event"]} for j in (data if isinstance(data, list) else [])
            if isinstance(j, dict) and isinstance(j.get("job"), str) and _ID.fullmatch(j["job"])
            and isinstance(j.get("event"), str) and _ID.fullmatch(j["event"])][-KEPT:]


def _tidy(folder: Path, kept: set) -> None:
    """The files of background checks no longer remembered."""
    for path in folder.glob("job-*"):
        name = path.name[4:20]
        if name not in kept:
            try:
                path.unlink()
            except OSError:
                pass  # still in use: next time


def latest_job(root: Path, out: str = ".llmproof") -> Job | None:
    """The background check the hook started last, if any."""
    folder = Path(root) / out / "hook"
    jobs = _jobs(folder)
    return Job(folder, jobs[-1]["job"]) if jobs else None


def _options(spec: dict) -> Options:
    """The options of a background check: only those the hook passes, each only with its type."""
    options = Options()
    for key, kinds in {**_PASSED, "budget": (int, float)}.items():
        value = spec.get(key)
        if key in spec and isinstance(value, kinds) and isinstance(value, bool) == (kinds is bool) and \
                (not isinstance(value, list) or all(isinstance(v, str) for v in value)):
            setattr(options, key, value)
    return options


def _restore() -> None:
    """The PYTHONPATH the hook had, as a check run by hand would see it: the folder added for importing llmproof
    (a pipx install's site-packages, with its own pytest) must never reach your tests."""
    try:
        yours = json.loads(os.environ.pop(_YOURS))
    except (KeyError, ValueError):
        return
    if isinstance(yours, str):
        os.environ["PYTHONPATH"] = yours
    elif yours is None:
        os.environ.pop("PYTHONPATH", None)


def background_job(spec_path: str) -> int:
    """``llmproof hook --job SPEC``: the check the hook started, run to the end (or until a newer one replaces it),
    its result written beside the spec."""
    _restore()
    if hasattr(os, "nice"):  # only on posix: Windows started it below normal priority (_start)
        try:
            os.nice(10)
        except OSError:
            pass  # it runs at the hook's priority
    spec_file = Path(spec_path)
    name = re.fullmatch(r"job-([0-9a-f]{16})\.json", spec_file.name)
    if not name:
        return 2
    job = Job(spec_file.parent, name.group(1))
    try:
        spec = json.loads(job.spec.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 2
    if not isinstance(spec, dict):
        return 2
    options = _options(spec)
    options.stop_file = str(job.stop)
    held = sandbox.take_lock(job.running)
    try:
        result = check(options)
        sandbox.write_own(job.result, json.dumps(report.to_json(result)))
    except OSError:
        return 2
    finally:
        if held is not None:
            held.close()
    return 0


def _alive(job: Job) -> bool:
    """Whether the job's check still runs: it holds its lock while it does."""
    held = sandbox.take_lock(job.running)
    if held is None:
        return True
    held.close()
    return False


def wake(stdin_text: str, options: Options | None = None) -> int:
    """``llmproof hook --wake``: beside the hook, in the background (Claude Code's asyncRewake). When the hook let
    the agent stop before this stop's check was done, it waits for the check and, with proof, exits 2: Claude Code
    wakes the agent with it. It stays quiet when the hook reported the check itself, when a newer check replaced it,
    and when the check finds nothing."""
    options = options or Options()
    if _off():
        return 0
    event = _event(stdin_text)
    if event.get("cwd"):
        options.path = event["cwd"]
    started = time.monotonic()
    me = _event_id(stdin_text)
    try:
        root = Path(options.path).resolve()
        repo = gitdiff.repo_root(root)
    except (gitdiff.GitError, OSError):
        return 0
    folder = repo / options.out / "hook"
    if sandbox.is_link(repo / options.out) or sandbox.is_link(folder) or gitdiff.tracked(repo, f"{options.out}/hook"):
        return 0  # a record a commit controls could put any text in front of the agent
    job = None
    while job is None:
        ids = [j["job"] for j in _jobs(folder) if j["event"] == me]
        if ids:
            job = Job(folder, ids[-1])
        elif time.monotonic() - started > RECORD_WAIT:
            return 0  # the hook checked this stop itself, or not at all
        else:
            time.sleep(0.2)
    while True:  # what the hook did with it: reported it, or left it to this entry
        try:
            claim = job.answered.read_text(encoding="utf-8")
        except OSError:
            claim = ""
        if claim:
            break
        if time.monotonic() - started > WAKE_LIMIT:
            return 0
        time.sleep(0.2)
    if claim != "wake":
        return 0
    seen_dead = 0
    while True:
        mine = {"job": job.id, "event": me}
        if _jobs(folder, unreadable=[mine])[-1:] != [mine]:
            return 0  # a newer check replaced it
        result = _read(job.result)
        if result is not None:
            break
        seen_dead = seen_dead + 1 if not _alive(job) else 0
        if seen_dead > 25 or time.monotonic() - started > WAKE_LIMIT:
            return 0  # it ended without a result (or never ends): the next stop checks again
        time.sleep(0.2)
    try:
        fd = os.open(job.woke, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except OSError:
        return 0  # reported already
    os.close(fd)
    return _answer(root, options, event, result, background=True)
