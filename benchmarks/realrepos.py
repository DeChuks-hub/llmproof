"""Run llmproof on real repositories' AI-written commits, one repository per throwaway machine.

    python benchmarks/realrepos.py matrix BATCH
    python benchmarks/realrepos.py setup ID --dir DIR --venv VENV --out RECORD.json
    python benchmarks/realrepos.py check ID --dir DIR --python PYTHON --out RECORD.json
    python benchmarks/realrepos.py summary RESULTS_DIR [--json SUMMARY.json]
    python benchmarks/realrepos.py gallery RESULTS_DIR

The repositories, and the rules they were picked by, are in real-repos.json. Each commit is
checked against the commit before it, the way `llmproof check` sees a change, with the intent
taken from the commit message. A repository's "language" (python unless it says javascript or go)
decides how its dependencies are installed: pip into a virtualenv, npm, pnpm or yarn by its
lockfile, or ``go mod download``.

``setup`` and ``check`` run a stranger's code. .github/workflows/real-repos.yml runs them on
GitHub's machines, in jobs whose token has no permissions and that see no secrets; don't run
them on your own machine. ``matrix``, ``summary`` and ``gallery`` only read files, and the last two
read what the checks hand back as data.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CASES = HERE / "real-repos.json"
# The settings llmproof's Claude Code hook uses: what an agent sees before it says "done".
LLMPROOF_ARGS = ["--examples", "150", "--max-mutants", "20", "--suite-timeout", "300", "--jobs", "2"]
# Seconds setup may take. With llmproof's 15 minutes and the upload, a job stays inside its 30-minute
# limit: one repository's dependency build that hung once used all 30, and left no result at all.
SETUP_BUDGET = 720
TEST_EXTRAS = ("test", "tests", "testing", "dev")
REQUIREMENTS = ("requirements.txt", "requirements-dev.txt", "requirements-test.txt", "requirements_dev.txt",
                "requirements_test.txt", "dev-requirements.txt", "test-requirements.txt",
                "requirements/dev.txt", "requirements/test.txt", "requirements/tests.txt")
_ID = re.compile(r"[a-z0-9][a-z0-9_.-]{0,80}")
_REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
_SHA = re.compile(r"[0-9a-f]{40}")
_PYTHON = re.compile(r"3\.\d{1,2}")
LANGUAGES = ("python", "javascript", "go")


def load(path: Path = CASES) -> list[dict]:
    """The repositories, each entry checked to be safe to hand to a workflow."""
    repos = json.loads(path.read_text(encoding="utf-8"))["repos"]
    for entry in repos:
        bad = [key for key, pattern in (("id", _ID), ("repo", _REPO), ("commit", _SHA), ("python", _PYTHON))
               if not (isinstance(entry.get(key), str) and pattern.fullmatch(entry[key]))]
        if not isinstance(entry.get("batch"), int):
            bad.append("batch")
        if entry.get("language", "python") not in LANGUAGES:
            bad.append("language")
        if bad:
            raise ValueError(f"{entry.get('id')!r} has a bad {', '.join(bad)}")
    ids = [entry["id"] for entry in repos]
    if len(set(ids)) != len(ids):
        raise ValueError("two repositories share an id")
    return repos


def entry_for(repo_id: str, path: Path = CASES) -> dict:
    for entry in load(path):
        if entry["id"] == repo_id:
            return entry
    raise SystemExit(f"no repository with id {repo_id!r} in {path.name}")


def matrix(batch: int, only: str = "", path: Path = CASES) -> list[dict]:
    """One batch, or with ``only`` (comma-separated ids, from any batch) just those repositories."""
    entries = load(path)
    if only.strip():
        wanted = [part.strip() for part in only.split(",") if part.strip()]
        unknown = sorted(set(wanted) - {e["id"] for e in entries})
        if unknown:
            raise ValueError(f"no repositories with ids {', '.join(unknown)}")
        chosen = [e for e in entries if e["id"] in wanted]
    else:
        chosen = [e for e in entries if e["batch"] == batch]
    return [{"id": e["id"], "repo": e["repo"], "python": e["python"], "language": e.get("language", "python")}
            for e in chosen]


def _pyproject(root: Path) -> dict:
    try:
        import tomllib
    except ImportError:  # Python 3.10 and older: no TOML reader, so only the plain install is tried
        return {}
    try:
        data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _table(value) -> dict:
    return value if isinstance(value, dict) else {}


def _strings(value) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def install_plan(root: Path, changed: list[str] | tuple = ()) -> list[list[str]]:
    """The pip installs that give a checkout its dependencies and its test tools, in order.

    Besides the test extras, an extra named after a folder the commit changes is installed: whoever
    works on src/fleet/ has the project's "fleet" extra. A folder below the root with a project of
    its own (claude-tooling/requirements.txt) is installed too when the commit changes files in it.
    """
    plan = []
    for folder in [".", *_subprojects(root, changed)]:
        plan += _project_plan(root, folder, changed)
    plan.append(["pytest"])
    return plan


def _has_project(folder: Path) -> bool:
    return any((folder / name).is_file() for name in ("pyproject.toml", "setup.py", "setup.cfg", *REQUIREMENTS))


def _subprojects(root: Path, changed) -> list[str]:
    """For each changed file, the nearest folder below the root that holds a project of its own."""
    found = []
    for path in changed:
        parts = Path(path).parts[:-1]
        for depth in range(len(parts), 0, -1):
            folder = "/".join(parts[:depth])
            if _has_project(root / folder):
                if folder not in found:
                    found.append(folder)
                break
    return found[:3]


def _project_plan(root: Path, folder: str, changed) -> list[list[str]]:
    """The installs one project folder asks for, with paths relative to the repository root."""
    here, prefix = root / folder, "" if folder == "." else folder + "/"
    meta = _pyproject(here)
    project, tool = _table(meta.get("project")), _table(meta.get("tool"))
    plan = []
    if any((here / name).is_file() for name in ("pyproject.toml", "setup.py", "setup.cfg")):
        if project:
            declared = _table(project.get("optional-dependencies"))
            folders = {part.lower().replace("-", "_") for path in changed for part in Path(path).parts[:-1]}
            extras = [e for e in TEST_EXTRAS if e in declared]
            extras += [e for e in declared if e not in extras and e.lower().replace("-", "_") in folders]
        else:  # setup.py or Poetry: the extras can't be read, and pip skips the ones that don't exist
            extras = ["test", "tests", "testing"]
        plan.append(["--editable", ("." if folder == "." else f"./{folder}") + (f"[{','.join(extras)}]" if extras else "")])
    groups = _table(meta.get("dependency-groups"))
    plan += [["--group", f"{prefix}pyproject.toml:{group}" if prefix else group] for group in TEST_EXTRAS if group in groups]
    loose = _strings(_table(tool.get("uv")).get("dev-dependencies"))
    for specs in _table(_table(tool.get("pdm")).get("dev-dependencies")).values():
        loose += _strings(specs)
    poetry = _table(tool.get("poetry"))
    tables = [_table(poetry.get("dev-dependencies"))]
    tables += [_table(_table(group).get("dependencies")) for group in _table(poetry.get("group")).values()]
    for table in tables:
        loose += [name for name in table if name.lower() != "python"]  # names only: Poetry's "^1.2" isn't pip's
    envs = _table(_table(tool.get("hatch")).get("envs"))
    for env in ("default", "test", "tests", "dev"):
        loose += _strings(_table(envs.get(env)).get("dependencies"))
    features = _table(_table(tool.get("pixi")).get("feature"))
    for feature in TEST_EXTRAS:  # pixi: PyPI packages only; a table entry is a path or the project itself
        specs = _table(_table(features.get(feature)).get("pypi-dependencies"))
        loose += [name for name, spec in specs.items() if isinstance(spec, str)]
    if loose:
        plan.append(sorted(set(loose)))
    plan += [["--requirement", prefix + name] for name in REQUIREMENTS if (here / name).is_file()]
    return plan


def _nearest(root: Path, changed, marker: str) -> list[str]:
    """For each changed file, the nearest folder below the root that holds ``marker`` (package.json, go.mod)."""
    found = []
    for path in changed:
        parts = Path(path).parts[:-1]
        for depth in range(len(parts), 0, -1):
            folder = "/".join(parts[:depth])
            if (root / folder / marker).is_file():
                if folder not in found:
                    found.append(folder)
                break
    return found


def _node_installs(here: Path) -> list[list[str]]:
    """One folder's install, by the lockfile it keeps: the locked install, then a plain one for a lockfile that
    has fallen behind its package.json."""
    if (here / "pnpm-lock.yaml").is_file():
        return [["corepack", "pnpm", "install", "--frozen-lockfile"], ["corepack", "pnpm", "install"]]
    if (here / "yarn.lock").is_file():  # Yarn 2 and later keep a .yarnrc.yml, and call a frozen install immutable
        locked = "--immutable" if (here / ".yarnrc.yml").is_file() else "--frozen-lockfile"
        return [["corepack", "yarn", "install", locked], ["corepack", "yarn", "install"]]
    if (here / "package-lock.json").is_file() or (here / "npm-shrinkwrap.json").is_file():
        return [["npm", "ci"], ["npm", "install"]]
    return [["npm", "install"]]


def node_plan(root: Path, changed: list[str] | tuple = ()) -> list[tuple[str, list[list[str]]]]:
    """(folder, its installs, each tried until one works) for a JavaScript or TypeScript checkout: the root's, and
    a folder below it that the commit changes files in and that keeps a lockfile of its own. A workspace's members
    have none, and install with the root."""
    folders = ["."] if (root / "package.json").is_file() else []
    for folder in _nearest(root, changed, "package.json"):
        here = root / folder
        if folder not in folders and any((here / name).is_file() for name in
                                         ("pnpm-lock.yaml", "yarn.lock", "package-lock.json", "npm-shrinkwrap.json")):
            folders.append(folder)
    return [(folder, _node_installs(root / folder)) for folder in folders[:3]]


def go_plan(root: Path, changed: list[str] | tuple = ()) -> list[tuple[str, list[list[str]]]]:
    """(folder, its installs) for a Go checkout: ``go mod download`` in each module the commit changes files in."""
    folders = _nearest(root, [path for path in changed if path.endswith(".go")], "go.mod")
    if not folders and (root / "go.mod").is_file():
        folders = ["."]
    return [(folder, [["go", "mod", "download"]]) for folder in folders[:3]]


def _install_other(record: dict, directory: Path, plan: list, deadline: float) -> None:
    """Run a JavaScript or Go install plan by ``deadline``: in each folder, its installs in turn until one works."""
    for folder, installs in plan:
        for cmd in installs:
            left = deadline - time.monotonic()
            if left < 30:
                record["setup"].append({"run": "out of time", "ok": False, "seconds": 0,
                                        "tail": f"setup may take {SETUP_BUDGET // 60} minutes; the rest was skipped"})
                return
            label = ("" if folder == "." else f"({folder}) ") + " ".join(cmd)
            if _step(record, label, cmd, min(900, left), cwd=directory / folder):
                break


def _venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _run(cmd: list[str], timeout: float, cwd: Path | None = None, env: dict | None = None):
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, stdin=subprocess.DEVNULL, env=env)
    except subprocess.TimeoutExpired:
        return None


def _step(record: dict, label: str, cmd: list[str], timeout: float, cwd: Path | None = None) -> bool:
    started = time.monotonic()
    done = _run(cmd, timeout, cwd=cwd)
    ok = done is not None and done.returncode == 0
    step = {"run": label, "ok": ok, "seconds": round(time.monotonic() - started, 1)}
    if not ok:
        step["tail"] = "timed out" if done is None else (done.stderr or done.stdout)[-1500:]
    record["setup"].append(step)
    return ok


# Install failures that another Python version may not have: an old pin with no wheel for a new Python.
_VERSION_TROUBLE = re.compile(r"Failed building wheel|failed-wheel-build|No matching distribution found|"
                              r"requires a different Python|Requires-Python")


def _older_pythons(version: str) -> list[str]:
    """Older interpreters the job installed, newest first, to retry on when an install needs one."""
    found = []
    for older in ("3.12", "3.11"):
        path = shutil.which(f"python{older}")
        if path and older < version:
            found.append(path)
    return found


def _install(record: dict, directory: Path, venv: Path, python: str, changed: list[str], deadline: float) -> None:
    """Create ``venv`` with ``python`` and install what the checkout's tests need into it, by ``deadline``."""
    def step(label: str, cmd: list[str], cap: float) -> bool:
        left = deadline - time.monotonic()
        if left < 30:  # a build that hangs must not take the time llmproof and the upload need
            if not record["setup"] or record["setup"][-1]["run"] != "out of time":
                record["setup"].append({"run": "out of time", "ok": False, "seconds": 0,
                                        "tail": f"setup may take {SETUP_BUDGET // 60} minutes; the rest was skipped"})
            return False
        return _step(record, label, cmd, min(cap, left), cwd=directory)

    if not step(f"venv ({python})", [python, "-m", "venv", str(venv)], 300):
        return
    pip = [str(_venv_python(venv)), "-m", "pip", "install", "--quiet", "--disable-pip-version-check"]
    step("pip install --upgrade pip", [*pip, "--upgrade", "pip"], 300)  # dependency groups need pip 25.1
    for args in install_plan(directory, changed):
        if step(("pip install " + " ".join(args))[:200], [*pip, *args], 900) or args[0] != "--editable":
            continue
        target, _, extras = args[1].partition("[")
        if extras:
            # One extra that won't install (a dev tool with no wheel here) must not keep out the rest.
            if step(f"pip install --editable {target}", [*pip, "--editable", target], 900):
                for extra in extras.rstrip("]").split(","):
                    step(f"pip install --editable {target}[{extra}]", [*pip, "--editable", f"{target}[{extra}]"], 900)
                continue
        # The project itself would not build: install what it depends on, and let the tests import it in place.
        needs = _strings(_table(_pyproject(directory / target).get("project")).get("dependencies"))
        if needs:
            step("pip install the project's dependencies", [*pip, *needs], 900)


def setup(entry: dict, directory: Path, venv: Path) -> dict:
    """Clone the repository at its commit and install what its tests need into a new virtualenv. When
    an install fails in a way an older Python may not, the older ones the job has are tried too, and
    the attempt with the fewest failures is kept. All of it fits in SETUP_BUDGET seconds."""
    started = time.monotonic()
    record = {key: entry.get(key) for key in ("id", "repo", "commit", "tool", "title", "batch")}
    record["setup"] = []
    url = f"https://github.com/{entry['repo']}.git"
    if not (_step(record, "git clone", ["git", "clone", "--quiet", "--no-tags", url, str(directory)], 600)
            and _step(record, "git checkout", ["git", "-C", str(directory), "checkout", "--quiet", "--detach",
                                               entry["commit"]], 120)):
        record["outcome"] = "setup failed"
        return record
    diff = _run(["git", "-C", str(directory), "diff", "--name-only", f"{entry['commit']}~1", entry["commit"]], 120)
    changed = diff.stdout.split() if diff is not None and diff.returncode == 0 else []
    language = entry.get("language", "python")
    if language != "python":
        # llmproof itself runs in its own virtualenv; this one, empty, is the --python the check step hands it
        record["language"], record["python"] = language, sys.executable
        _step(record, f"venv ({sys.executable})", [sys.executable, "-m", "venv", str(venv)], 300)
        os.environ.setdefault("COREPACK_ENABLE_DOWNLOAD_PROMPT", "0")  # corepack fetches pnpm or yarn unasked
        plan = node_plan(directory, changed) if language == "javascript" else go_plan(directory, changed)
        _install_other(record, directory, plan, started + SETUP_BUDGET)
        return record
    attempts, deadline = [], started + SETUP_BUDGET
    for n, python in enumerate([sys.executable, *_older_pythons(entry["python"])]):
        if attempts and time.monotonic() > deadline - 120:
            break  # no time left to try another Python
        attempt = {"setup": [], "venv": venv.with_name(f"{venv.name}-{n}"), "python": python}
        _install(attempt, directory, attempt["venv"], python, changed, deadline)
        attempts.append(attempt)
        failed = [s for s in attempt["setup"] if not s["ok"]]
        if not failed or not any(_VERSION_TROUBLE.search(s.get("tail", "")) for s in failed):
            break
    best = min(attempts, key=lambda a: sum(not s["ok"] for s in a["setup"]))
    for attempt in attempts:
        if attempt is not best:
            shutil.rmtree(attempt["venv"], ignore_errors=True)
    if best["venv"].exists():
        venv.symlink_to(best["venv"], target_is_directory=True)  # a virtualenv can't be moved, but it can be pointed at
    for attempt in attempts:  # every attempt stays on the record, the kept one last
        if attempt is not best:
            record["setup"] += [dict(s, run=f"(not kept) {s['run']}") for s in attempt["setup"]]
    record["setup"] += best["setup"]
    record["python"] = best["python"]
    return record


def check(record: dict, directory: Path, python: Path, timeout: float = 900) -> dict:
    """Run llmproof on the checked-out commit, against its parent; the result goes into the record."""
    if record.get("outcome") == "setup failed" or not (directory / ".git").exists():
        record["outcome"] = "setup failed"
        return record
    out = directory.parent / f"{record['id']}.llmproof.json"
    cmd = [sys.executable, "-m", "llmproof", "check", str(directory), "--base", f"{record['commit']}~1",
           "--json-out", str(out), "--python", str(python), *LLMPROOF_ARGS]
    # Without the dispatch event, the intent comes only from the commit message, as on a developer's machine.
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_EVENT_PATH"}
    env["PYTHONUTF8"] = "1"
    started = time.monotonic()
    done = _run(cmd, timeout, env=env)
    record["seconds"] = round(time.monotonic() - started, 1)
    record["log"] = "" if done is None else done.stderr[-4000:]
    if done is None:
        record["outcome"] = "timeout"
        return record
    record["exit"] = done.returncode
    try:
        record["result"] = json.loads(out.read_text(encoding="utf-8"))
        record["outcome"] = record["result"]["verdict"]
    except (OSError, ValueError, KeyError, TypeError):
        record["outcome"] = "error"
        record["error"] = (done.stderr or done.stdout)[-3000:]
    return record


def _text(value, limit: int = 160) -> str:
    """A value read from a result, which strangers' code could have written: plain, short text."""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ""
    return " ".join(str(value).split())[:limit]


def _cell(value, limit: int = 160) -> str:
    """Plain text that GitHub shows as it is: no HTML, link, mention or code span, and safe in a table cell."""
    text = _text(value, limit)
    for raw, safe in (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ("|", "\\|"), ("`", "'"), ("@", "@\u200b"),
                      ("[", "\\["), ("]", "\\]"), ("://", ":/\u200b/"), ("www.", "www\u200b.")):
        text = text.replace(raw, safe)
    return text


def row(record: dict) -> dict:
    """One repository's outcome, with every field type-checked and cut to length."""
    result = _table(record.get("result"))
    stats = _table(result.get("stats"))
    findings = [f for f in result.get("findings", []) if isinstance(f, dict)][:20] \
        if isinstance(result.get("findings"), list) else []
    notes = [n for n in _strings(result.get("notes")) if not n.startswith("hid ")]  # in CI, always the GITHUB_* names
    failed = [s for s in record.get("setup", []) if isinstance(s, dict) and not s.get("ok")
              and not str(s.get("run", "")).startswith("(not kept)")] if isinstance(record.get("setup"), list) else []
    outcome = _text(record.get("outcome"), 20) or "no result"
    detail = _text(result.get("stopped"), 4000) or (notes[0] if notes else "")  # why a check stopped comes first
    if outcome in ("error", "setup failed", "timeout", "no result"):
        tail = _text(record.get("error"), 4000) or (_text(failed[0].get("tail"), 4000) if failed else "")
        detail = tail[-200:]
    return {
        "id": _text(record.get("id"), 80), "repo": _text(record.get("repo"), 120), "tool": _text(record.get("tool"), 40),
        "commit": _text(record.get("commit"), 40)[:9], "outcome": outcome,
        "seconds": record.get("seconds") if isinstance(record.get("seconds"), (int, float)) else None,
        "installs_failed": [_text(s.get("run"), 120) for s in failed],
        "stats": {k: stats[k] for k in ("functions", "inputs", "mutants", "killed", "survived", "unproven", "dropped")
                  if isinstance(stats.get(k), int)},
        "findings": [{k: _text(f.get(k), 300) for k in ("kind", "function", "input", "expected", "actual")}
                     | {"line": _text(_table(f.get("suspect")).get("line"), 10)} for f in findings],
        "intended": len(result.get("intended")) if isinstance(result.get("intended"), list) else 0,
        "detail": detail,
    }


def summary(rows: list[dict]) -> str:
    counts = {}
    for r in rows:
        counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
    kinds = {}
    for r in rows:
        for f in r["findings"]:
            kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
    minutes = sum(r["seconds"] or 0 for r in rows) / 60
    lines = ["### llmproof on real repositories' AI-written commits", "",
             f"{len(rows)} repositories: " + ", ".join(f"{n} {k}" for k, n in sorted(counts.items())) +
             f". Findings: {', '.join(f'{n} {k}' for k, n in sorted(kinds.items())) or 'none'}. "
             f"llmproof ran for {minutes:.1f} minutes in all.", "",
             "| repository | AI tool | commit | verdict | findings | functions | inputs | bugs planted / caught | time | note |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        s = r["stats"]
        found = ", ".join(sorted(f"{f['kind']}" for f in r["findings"])) or "-"
        planted = f"{s.get('mutants', 0)} / {s.get('killed', 0)}" if s else "-"
        seconds = f"{r['seconds']:.0f}s" if r["seconds"] is not None else "-"
        lines.append(f"| {_cell(r['repo'])} | {_cell(r['tool'])} | {_cell(r['commit'])} | {_cell(r['outcome'])} | "
                     f"{_cell(found)} | {s.get('functions', '-')} | {s.get('inputs', '-')} | {planted} | {seconds} | "
                     f"{_cell(r['detail'], 120)} |")
    return "\n".join(lines) + "\n"


def _span(value, limit: int = 300) -> str:
    """A value in an inline code span it can't close."""
    return "`" + _text(value, limit).replace("`", "'") + "`"


def _fence(code: str) -> str:
    """Code in a fence longer than any run of backticks inside it, so it can't close the fence."""
    ticks = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", code)), default=0))
    return f"{ticks}python\n{code.rstrip()}\n{ticks}"


# What a finding's two values are, in the order its test holds them: what the test expects, then what it gets
# where it fails. A behaviour change's test pins the old behaviour and fails on the new; a test for a new test that
# can't fail pins the new behaviour and fails on the old; the others pin your code and fail with a planted bug.
_PAIR_WORDS = {"changed": ("Before:", "now"), "caller": ("Before:", "now"), "cant-fail": ("Now:", "before"),
               "weak-tests": ("Your code:", "with the planted bug"), "untested": ("Your code:", "with the planted bug")}


def gallery(records: list[dict]) -> str:
    """Every finding in the records, each under the repository and commit it was found in, with its input
    and the test that proves it. The records are read as data, since strangers' code ran where they
    were written: each field is type-checked and cut to length, and code goes in fences."""
    lines = []
    for record in records:
        result = _table(record.get("result"))
        findings = [f for f in result.get("findings", []) if isinstance(f, dict)][:20] \
            if isinstance(result.get("findings"), list) else []
        repo, commit = _text(record.get("repo"), 120), _text(record.get("commit"), 40)
        if not findings or not _REPO.fullmatch(repo) or not _SHA.fullmatch(commit):
            continue
        seconds = record.get("seconds")
        took = f", in {seconds}s" if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) else ""
        lines += [f"## {repo}", "", f"Commit [{commit[:9]}](https://github.com/{repo}/commit/{commit}) "
                  f"({_cell(record.get('tool'), 40)}): {_span(record.get('title'), 160)}. "
                  f"{len(findings)} finding{'s' if len(findings) != 1 else ''}{took}.", ""]
        for number, f in enumerate(findings, 1):
            test = _table(f.get("test"))
            lines += [f"### {number}. {_cell(f.get('title'), 80)}: {_span(f.get('function'), 160)}", "",
                      f"- Input: {_span(f.get('input'))}"]
            if f.get("expected") or f.get("actual"):
                first, then = _PAIR_WORDS.get(f.get("kind"), ("Expected", "got"))
                lines.append(f"- {first} {_span(f.get('expected'))}; {then} {_span(f.get('actual'))}")
            lines += [f"- Checked: {_cell(f.get('checked'), 200)}", f"- Run: {_span(test.get('command'), 400)}", "",
                      _fence(test.get("source") if isinstance(test.get("source"), str) else ""), ""]
    return "\n".join(lines) + "\n" if lines else "No findings.\n"


# Bytes of findings on the run's page: GitHub drops a step's summary over 1 MiB, and the table comes first.
FINDINGS_LIMIT = 900_000


def findings_section(records: list[dict], limit: int = FINDINGS_LIMIT, path: Path = CASES) -> str:
    """Every finding, with its input and the test that proves it, in a section of the run's page that opens
    on a click, so a proof can be read there without downloading the results. Only a record of a
    repository and commit in real-repos.json is shown, since the job that wrote it ran strangers' code. A
    repository whose findings would take the section past the limit is named instead."""
    known = {(entry["repo"], entry["commit"]) for entry in load(path)}
    parts, left_out, size = [], [], 0
    for record in records:
        if (record.get("repo"), record.get("commit")) not in known:
            continue
        text = gallery([record])
        if text == "No findings.\n":
            continue
        if size + len(text.encode("utf-8")) > limit:
            left_out.append(_cell(record.get("repo"), 120))
            continue
        parts.append(text)
        size += len(text.encode("utf-8"))
    if not parts and not left_out:
        return ""
    lines = ["", "<details><summary>Every finding, with its input and the test that proves it</summary>", "", *parts]
    if left_out:
        lines += [f"Left out, to keep this page under GitHub's limit: {', '.join(left_out)}. "
                  "Their findings are in their result-* artifacts.", ""]
    return "\n".join([*lines, "</details>", ""])


def _read_records(folder: Path) -> list[dict]:
    records = []
    for path in sorted(folder.glob("*.json")):
        if path.name.endswith(".llmproof.json"):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            records.append(data)
    return records


def _write(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=1), encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run llmproof on real repositories' AI-written commits.")
    sub = parser.add_subparsers(dest="command", required=True)
    m = sub.add_parser("matrix", help="print one batch as a GitHub Actions matrix")
    m.add_argument("batch", type=int)
    m.add_argument("--only", default="", help="just these repository ids, comma-separated, from any batch")
    s = sub.add_parser("setup", help="clone one repository and install its dependencies (strangers' code)")
    s.add_argument("id")
    s.add_argument("--dir", required=True, type=Path)
    s.add_argument("--venv", required=True, type=Path)
    s.add_argument("--out", required=True, type=Path)
    c = sub.add_parser("check", help="run llmproof on one set-up repository (strangers' code)")
    c.add_argument("id")
    c.add_argument("--dir", required=True, type=Path)
    c.add_argument("--python", required=True, type=Path)
    c.add_argument("--out", required=True, type=Path)
    c.add_argument("--timeout", type=float, default=900, help="seconds llmproof may take (default: 900)")
    t = sub.add_parser("summary", help="a Markdown table of every record in a folder")
    t.add_argument("folder", type=Path)
    t.add_argument("--json", type=Path, help="also write the rows as JSON")
    t.add_argument("--findings", action="store_true",
                   help="then every finding, with its input and test, in a section that opens on a click")
    g = sub.add_parser("gallery", help="every finding in a folder of records, with its test, as Markdown")
    g.add_argument("folder", type=Path)
    args = parser.parse_args(argv)
    if args.command == "matrix":
        print(json.dumps(matrix(args.batch, args.only)))
    elif args.command == "setup":
        record = setup(entry_for(args.id), args.dir.resolve(), args.venv.resolve())
        _write(args.out, record)
        print(f"{record['id']}: " + ", ".join(f"{s['run']} {'ok' if s['ok'] else 'FAILED'}" for s in record["setup"]))
    elif args.command == "check":
        try:
            record = json.loads(args.out.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            entry = entry_for(args.id)
            record = {key: entry.get(key) for key in ("id", "repo", "commit", "tool", "title", "batch")}
            record["outcome"] = "setup failed"
        record = check(record, args.dir.resolve(), args.python, args.timeout)
        _write(args.out, record)
        print(f"{record['id']}: {record['outcome']}" + (f" in {record['seconds']}s" if "seconds" in record else ""))
        if record.get("error"):
            print(record["error"])
    elif args.command == "gallery":
        sys.stdout.write(gallery(_read_records(args.folder)))
    else:
        records = _read_records(args.folder)
        rows = [row(r) for r in records]
        sys.stdout.write(summary(rows))
        if args.findings:
            sys.stdout.write(findings_section(records))
        if args.json:
            args.json.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
