"""The public benchmark: llmproof on SWE-bench patches that pass the official tests but are wrong.

PatchDiff ("Are 'Solved Issues' in SWE-bench Really Solved Correctly?", Wang et al., 2025) ran
three agents' plausible patches, the ones SWE-bench Verified counts as solved, against all of
their projects' developer tests and against differential tests. Its released results say which of
those patches are wrong. This script takes a sample of them, each with its accepted fix as the
correct case, and runs llmproof on both in SWE-bench's own containers. The accepted fix runs as the
project merged it, with the test changes it made in the same commit; the wrong patch runs as the
agent submitted it.

    python swebench.py fetch DIR                 the published results and the dataset (cloud only)
    python swebench.py explore DIR               print what the results hold
    python swebench.py select DIR --count N      choose the patches: pilot.json on stdout
    python swebench.py matrix PILOT              the GitHub Actions matrix for them
    python swebench.py check ID PILOT BUNDLE OUT run llmproof on one patch and its fix (needs Docker)
    python swebench.py summary DIR               the table, from every check's result.json

Only the standard library: it runs on a fresh machine before anything is installed.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

PATCHDIFF = "https://zenodo.org/records/17074796/files/PatchDiff_0908.7z?download=1"
PREDS = "https://raw.githubusercontent.com/ZJU-CTAG/PatchDiff/main/data/tool_results/{tool}/all_preds.jsonl"
TOOLS = ("20241029_OpenHands-CodeAct-2.1-sonnet-20241022_verified",
         "20241221_codestory_midwit_claude-3-5-sonnet_swe-search", "20250110_learn_by_interact_claude3.5")
ROWS = ("https://datasets-server.huggingface.co/rows?dataset=princeton-nlp%2FSWE-bench_Verified&config=default"
        "&split=test&offset={offset}&length=100")


RETRY_WAITS = (30, 120)  # seconds before a download's second and third tries


def _tried(download, url: str):
    """download(), tried again after a server error, a refusal to serve more now, or a dropped connection:
    Zenodo and Hugging Face sometimes answer 502 to 504, and run 50876019604 ended on one. Any other
    refusal (a 404, say) ends the run at once."""
    for wait in RETRY_WAITS:
        try:
            return download()
        except OSError as err:  # HTTPError and URLError are OSErrors, and so are timeouts and resets
            if isinstance(err, urllib.error.HTTPError) and err.code < 500 and err.code != 429:
                raise
            print(f"{url.split('?')[0]}: {err}; trying again in {wait} s", file=sys.stderr, flush=True)
            time.sleep(wait)
    return download()


def _get(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)

    def download() -> Path:
        with urllib.request.urlopen(url, timeout=300) as response, open(dest, "wb") as fh:  # noqa: S310 (fixed URLs)
            while chunk := response.read(1 << 20):
                fh.write(chunk)
        return dest
    return _tried(download, url)


def _get_json(url: str):
    def download():
        with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 (fixed URLs)
            return json.load(response)
    return _tried(download, url)


def fetch(folder: Path) -> None:
    """PatchDiff's released results, the three agents' patches, and SWE-bench Verified."""
    archive = _get(PATCHDIFF, folder / "patchdiff.7z")
    subprocess.run(["7z", "x", "-y", f"-o{folder / 'patchdiff'}", str(archive)], check=True,
                   stdout=subprocess.DEVNULL)
    for tool in TOOLS:
        _get(PREDS.format(tool=tool), folder / "preds" / f"{tool}.jsonl")
    rows = []
    for offset in range(0, 500, 100):
        rows += [r["row"] for r in _get_json(ROWS.format(offset=offset))["rows"]]
    (folder / "verified.json").write_text(json.dumps(rows), encoding="utf-8")
    print(f"fetched {len(rows)} SWE-bench Verified instances and the PatchDiff results")


def explore(folder: Path) -> None:
    """What the released results hold: the folders, and the start of every small text file."""
    base = folder / "patchdiff"
    for path in sorted(base.rglob("*")):
        depth = len(path.relative_to(base).parts)
        if path.is_dir() and depth <= 4:
            files = sum(1 for p in path.iterdir() if p.is_file())
            print(f"{'  ' * depth}{path.name}/  ({files} files)")
    shown = 0
    for path in sorted(base.rglob("*")):
        if path.is_file() and path.suffix in (".json", ".jsonl", ".csv", ".txt", ".md") and shown < 40:
            shown += 1
            text = path.read_text(encoding="utf-8", errors="replace")
            print(f"\n=== {path.relative_to(base)} ({path.stat().st_size} bytes)\n{text[:600]}")
    print("\n=== The developer tests each chosen wrong patch fails, and whether the check runs each one's file")
    failing(folder)


def failing(folder: Path, count: int = 30) -> None:
    """For each wrong patch ``select`` chooses, the developer tests PatchDiff saw it fail that the accepted fix passes,
    and whether each one's file is among the fix's own test files: the only tests the check hands llmproof (--tests).
    A test it fails in another file is a test llmproof never runs, so the change it breaks there can't be shown."""
    failed = _developer(folder)
    for task in select(folder, count):
        tests = failed.get((task["tool"], task["instance"]), [])
        inside = [name for name in tests if str(name).split("::")[0] in task["tests"]]
        print(f"{task['id']}: fails {len(tests)}, {len(inside)} in the fix's test files {task['tests']}")
        for name in tests[:8]:
            print(f"    {'in ' if name in inside else 'out'} {name}")


# ---------------------------------------------------------------- choosing the patches

TOOL_NAMES = {"OpenHands": TOOLS[0], "CodeStory": TOOLS[1], "LearnByInteract": TOOLS[2]}
# Django runs its tests with its own runner, not pytest, so llmproof's test-based checks can't run there.
SKIP_REPOS = {"django/django"}


def _wrong(folder: Path) -> dict:
    """{(tool, instance): why it is wrong}, from PatchDiff's released verdicts: a developer test the
    accepted fix passes and the patch fails, on behaviour (RQ1), or a manual verdict of a regression
    or a partial fix (RQ3/4)."""
    results = folder / "patchdiff" / "PatchDiff" / "results"
    wrong = {}
    for tool in TOOL_NAMES:
        runall = json.loads((results / f"RQ1_{tool}_runall.json").read_text(encoding="utf-8"))
        for instance, entry in runall.items():
            if entry.get("difference") == "functionality" and entry.get("oracle_pass_model_fail"):
                wrong[(tool, instance)] = f"fails {len(entry['oracle_pass_model_fail'])} developer test(s) the fix passes"
    for line in (results / "RQ34.csv").read_text(encoding="utf-8").splitlines()[1:]:
        tool, instance, _pattern, correctness = line.split(",")
        if correctness.startswith("incorrect"):
            wrong.setdefault((tool, instance), f"judged by hand: {correctness.replace('_', ' ')}")
    return wrong


def _developer(folder: Path) -> dict:
    """{(tool, instance): the developer tests PatchDiff saw its patch fail that the accepted fix passes (RQ1)}."""
    results = folder / "patchdiff" / "PatchDiff" / "results"
    failed = {}
    for tool in TOOL_NAMES:
        for instance, entry in json.loads((results / f"RQ1_{tool}_runall.json").read_text(encoding="utf-8")).items():
            failed[(tool, instance)] = list(entry.get("oracle_pass_model_fail") or [])
    return failed


def _strip_scratch(patch: str) -> str:
    """The patch without new files at the repository's root: the scripts an agent writes to reproduce
    the issue (reproduce.py), which are no part of its fix."""
    sections = ["diff --git" + s for s in patch.split("diff --git")[1:]]
    kept = [s for s in sections if not ("--- /dev/null" in s and "/" not in s.split("\n", 1)[0].split(" b/")[-1])]
    return "".join(kept)


def select(folder: Path, count: int, only: set | None = None) -> list[dict]:
    """``count`` wrong patches, taking turns between projects so no one project dominates, each with
    everything its check needs: the agent's patch, the accepted fix and its test changes, the issue and the
    test files, and the developer tests the patch fails (at most 8), for the summary. ``only``: of those, just the
    cases with these ids (tool/instance), to run again the ones an earlier run missed."""
    rows = {r["instance_id"]: r for r in json.loads((folder / "verified.json").read_text(encoding="utf-8"))}
    developer = _developer(folder)
    preds = {}
    for tool, name in TOOL_NAMES.items():
        for line in (folder / "preds" / f"{name}.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                p = json.loads(line)
                preds[(tool, p["instance_id"])] = p.get("model_patch") or ""
    by_repo: dict[str, list] = {}
    for (tool, instance), why in sorted(_wrong(folder).items()):
        row = rows.get(instance)
        patch = _strip_scratch(preds.get((tool, instance), ""))
        if row is None or not patch.strip() or row["repo"] in SKIP_REPOS:
            continue
        tests = sorted({line[6:] for line in row["test_patch"].splitlines()
                        if line.startswith("+++ b/") and line.endswith(".py")})
        by_repo.setdefault(row["repo"], []).append({
            "id": f"{tool}/{instance}", "tool": tool, "instance": instance, "repo": row["repo"], "why": why,
            "base": row["base_commit"], "version": row["version"], "fix": row["patch"],
            "fix_tests": row["test_patch"], "wrong": patch, "issue": row["problem_statement"][:4000], "tests": tests,
            "developer": developer.get((tool, instance), [])[:8]})
    chosen = []
    while len(chosen) < count and any(by_repo.values()):
        for repo in sorted(by_repo):
            if by_repo[repo] and len(chosen) < count:
                chosen.append(by_repo[repo].pop(0))
    return [task for task in chosen if not only or task["id"] in only]


def matrix(pilot: Path) -> str:
    return json.dumps([{"task": t["id"], "slot": n} for n, t in enumerate(json.loads(pilot.read_text(encoding="utf-8")))])


# ---------------------------------------------------------------- checking one patch

IMAGE = "swebench/sweb.eval.x86_64.{}:latest"  # SWE-bench's own image for the task, from Docker Hub
TESTBED = "/opt/miniconda3/envs/testbed/bin/python"


def _pull(image: str) -> subprocess.CompletedProcess:
    """Pull the task's image from Docker Hub. On 16 December every pull on some of GitHub's runner images failed
    ("authentication required - incorrect username or password", or "failed to resolve ref"), and no task ran.
    Anyone may pull these public images, so a failed pull gets one more try, a few seconds later, with no stored
    login. If that fails too, the reason says which registry mirrors the runner's Docker uses."""
    pulled = subprocess.run(["docker", "pull", "-q", image], capture_output=True, text=True, timeout=900)
    if pulled.returncode == 0:
        return pulled
    time.sleep(5)
    with tempfile.TemporaryDirectory() as empty:
        again = subprocess.run(["docker", "pull", "-q", image], capture_output=True, text=True, timeout=900,
                               env={**os.environ, "DOCKER_CONFIG": empty})
    if again.returncode != 0:
        mirrors = subprocess.run(["docker", "info", "--format", "{{json .RegistryConfig.Mirrors}}"],
                                 capture_output=True, text=True, timeout=60).stdout.strip()
        again.stderr = f"{pulled.stderr.strip()[-150:]} | with no login: {again.stderr.strip()[-150:]} | " \
                       f"mirrors: {mirrors or 'none'}"
    return again


def check(slot: int, pilot: Path, bundle: Path, out: Path, tools: str = "llmproof") -> None:
    """Run the tools (llmproof, and mutmut and CrossHair to compare) on the accepted fix and on the wrong
    patch, inside the task's SWE-bench container, with no network. Writes out/result.json."""
    task = json.loads(pilot.read_text(encoding="utf-8"))[slot]
    task["tools"] = [t for t in tools.split(",") if t in ("llmproof", "mutmut", "crosshair")]
    out.mkdir(parents=True, exist_ok=True)
    (out / "task.json").write_text(json.dumps(task), encoding="utf-8")
    image = IMAGE.format(task["instance"].replace("__", "_1776_").lower())
    pulled = _pull(image)
    if pulled.returncode != 0:
        result = {"task": task["id"], "stopped": f"no image: {pulled.stderr.strip()[-400:]}"}
    else:
        name, late = f"llmproof-check-{slot}", None
        try:
            subprocess.run(["docker", "run", "--rm", "--name", name, "--network", "none", "-v",
                            f"{bundle.resolve()}:/bundle:ro", "-v", f"{out.resolve()}:/work", image,
                            "/opt/miniconda3/bin/python", "/bundle/swebench.py", "inside", "/work/task.json", "/work"],
                           timeout=2400, check=False)
        except subprocess.TimeoutExpired:
            subprocess.run(["docker", "kill", name], capture_output=True, timeout=120)
            late = "out of time after 40 minutes"
        found = out / "inside.json"
        result = json.loads(found.read_text(encoding="utf-8")) if found.exists() else {"stopped": "the container stopped"}
        if late and not all(case in result.get("cases", {}) for case in ("fix", "wrong")):
            result["stopped"] = late
        result["task"] = task["id"]
    for key in ("tool", "instance", "repo", "why"):
        result[key] = task[key]
    result["developer"], result["tests"] = task.get("developer", []), task.get("tests", [])  # for the summary
    (out / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps({k: result.get(k) for k in ("task", "stopped")}))


def _git(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", "/testbed", "-c", "user.email=bench@llmproof", "-c", "user.name=bench", *args],
                          input=stdin, capture_output=True, text=True, timeout=600)


def inside(task_path: Path, out: Path) -> None:
    """In the container: install llmproof (no network: from the bundle), then for each case reset the
    repository to the task's base, apply the patch, commit it, and run llmproof against the base. The accepted
    fix is applied with its test changes, as the project merged it: llmproof sets aside the tests a change
    edits, as it would in a real pull request. The wrong patch is applied as the agent submitted it."""
    task = json.loads(task_path.read_text(encoding="utf-8"))
    wheel = next(Path("/bundle").glob("llmproof-*.whl"))
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--no-index", "--no-deps", str(wheel)], check=True)
    said = subprocess.run([TESTBED, "--version"], capture_output=True, text=True)  # "Python 3.9.18"
    found = re.search(r"(\d+)\.(\d+)", said.stdout + said.stderr)
    version = f"{found.group(1)}.{found.group(2)}" if found else "0.0"
    result = {"python": version, "cases": {}}
    if tuple(int(p) for p in version.split(".")) < (3, 9):
        result["stopped"] = f"the task's Python is {version}; llmproof needs 3.9 or later"
        (out / "inside.json").write_text(json.dumps(result), encoding="utf-8")
        return
    if subprocess.run([TESTBED, "-m", "pytest", "--version"], capture_output=True).returncode != 0:
        # SWE-bench's sympy environments run tests with sympy's own runner; llmproof runs them with pytest.
        # The base Python's pip installs into the task's environment: that environment's own pip can be too
        # old to read the wheels' metadata.
        pip = subprocess.run([sys.executable, "-m", "pip", "--python", TESTBED, "install", "--no-index",
                              "--find-links", "/bundle/wheels", "pytest"], capture_output=True, text=True, timeout=600)
        ok = subprocess.run([TESTBED, "-m", "pytest", "--version"], capture_output=True).returncode == 0
        result["installed"] = "pytest" if ok else f"pytest failed: {(pip.stderr or pip.stdout).strip()[-400:]}"
    tools = task.get("tools") or ["llmproof"]
    for tool in tools:
        if tool in ("mutmut", "crosshair"):
            result.setdefault("installed_tools", {})[tool] = _install(tool)
    base = _git("rev-parse", "HEAD").stdout.strip()

    def save() -> None:  # after every run: a container stopped for time still hands back what it found
        (out / "inside.part").write_text(json.dumps(result), encoding="utf-8")
        (out / "inside.part").replace(out / "inside.json")

    for case in ("fix", "wrong"):
        _git("reset", "-q", "--hard", base)
        _git("clean", "-q", "-f", "-d")
        failed = None
        for patch in [task[case]] + ([task["fix_tests"]] if case == "fix" and task.get("fix_tests") else []):
            applied = _git("apply", "--whitespace=nowarn", "-", stdin=patch)
            if applied.returncode != 0:
                failed = applied.stderr.strip()[-300:]
                break
        if failed is not None:
            result["cases"][case] = {"stopped": f"the patch does not apply: {failed}"}
            continue
        _git("add", "-A")
        _git("commit", "-q", "-m", case)
        tests = [t for t in task["tests"] if (Path("/testbed") / t).exists()]  # with the files the fix's tests add
        result["cases"][case] = runs = {}
        runs["llmproof"] = _llmproof(task, case, base, tests, out)
        save()
        if "mutmut" in tools:
            runs["mutmut"] = _timed(_mutmut, base, tests, out, case)
            save()
        if "crosshair" in tools:
            runs["crosshair"] = _timed(_crosshair, base, runs["llmproof"].get("changed") or [])
        if case == "wrong" and task.get("developer"):  # last: it checks the old code out, and back
            result["developer_runs"] = _developer_runs(task["developer"], base)
    save()


LIMIT = 240  # seconds each tool gets for each case: llmproof's --budget, mutmut's run, CrossHair's searches


def _timed(function, *args) -> dict:
    import time

    started = time.monotonic()
    try:
        found = function(*args)
    except subprocess.TimeoutExpired:
        found = {"stopped": "out of time"}
    found["seconds"] = round(time.monotonic() - started, 1)
    return found


def _install(tool: str) -> str:
    """mutmut or CrossHair, from the bundle's wheels, into the task's environment (no network)."""
    # whatthepatch reads the patch for mutmut's --use-patch-file; without it mutmut stops after its first test run
    packages = {"mutmut": ["mutmut", "whatthepatch"], "crosshair": ["crosshair-tool"]}[tool]
    pip = subprocess.run([sys.executable, "-m", "pip", "--python", TESTBED, "install", "--no-index", "--find-links",
                          "/bundle/wheels", *packages], capture_output=True, text=True, timeout=900)
    ok = all(subprocess.run([sys.executable, "-m", "pip", "--python", TESTBED, "show", package],
                            capture_output=True).returncode == 0 for package in packages)  # pip show: one at a time
    return "ok" if ok else f"failed: {(pip.stderr or pip.stdout).strip()[-300:]}"


def _llmproof(task: dict, case: str, base: str, tests: list, out: Path) -> dict:
    import time

    report = out / f"{case}.json"
    argv = [sys.executable, "-m", "llmproof", "check", "/testbed", "--base", base, "--intent", task["issue"],
            "--python", TESTBED, "--json-out", str(report), "--max-functions", "10", "--examples", "100",
            "--budget", str(LIMIT), "--suite-timeout", str(LIMIT), "--task-examples", "--quiet"]
    for t in tests:
        argv += ["--tests", t]
    started = time.monotonic()
    run = subprocess.run(argv, capture_output=True, text=True, timeout=900)
    found = {"seconds": round(time.monotonic() - started, 1), "exit": run.returncode}
    if report.exists():
        data = json.loads(report.read_text(encoding="utf-8"))
        found.update(_kept(data))
        shown = data.get("task_examples") or {}  # the issue's own example on both versions: reported, never counted
        found["examples"] = {"state": shown.get("state"), "why": shown.get("why"), "leaves_it": shown.get("leaves_it"),
                             "blocked": shown.get("blocked"), "stopped": shown.get("stopped"),
                             **{k: len(shown.get(k) or []) for k in ("confirmed", "unchanged", "differs")},
                             **{k: shown.get(k) for k in ("lines", "stated", "as_shown", "unsteady", "unfit")}}
    else:
        found["stopped"] = (run.stderr or run.stdout).strip()[-500:]
    return found


def _kept(data: dict) -> dict:
    """What a case's result keeps of llmproof's JSON report: its verdict, stats and first notes, and each finding's
    kind, function and input, with the place of a test it breaks among the other test files llmproof ran (its "found
    in" fact), which the case-by-case details show. The facts were left out, and so was that place (run 50823457562)."""
    return {"verdict": data.get("verdict"), "stats": data.get("stats"), "notes": data.get("notes", [])[:8],
            "changed": data.get("changed", []), "flagged": bool(data.get("findings")),
            "findings": [{**{k: f.get(k) for k in ("kind", "function", "input", "expected", "actual")},
                          "facts": [x for x in f.get("facts") or [] if isinstance(x, dict) and x.get("label") == "found in"]}
                         for f in data.get("findings", [])],
            "intended": [{k: i.get(k) for k in ("function", "call", "before", "now", "matched", "via", "setting")}
                         for i in data.get("intended", [])][:10]}


def _in_group(argv: list, limit: int) -> tuple[str, bool]:
    """argv's output, and whether it finished within ``limit`` seconds. It runs in a process group of its
    own, so a run that is cut short takes the test runs it started with it."""
    import signal

    proc = subprocess.Popen(argv, cwd="/testbed", stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", start_new_session=True,
                            env=dict(os.environ, PYTHONUTF8="1"))  # mutmut prints emoji, whatever the locale
    try:
        return proc.communicate(timeout=limit)[0], True
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        return proc.communicate()[0], False


_SUMMARY_LINE = re.compile(r"^(PASSED|FAILED|ERROR|XFAIL|XPASS) (\S+)", re.M)  # pytest -rA: "FAILED a.py::test_x - ..."


def _developer_runs(tests: list, base: str, limit: float = 300.0) -> dict:
    """The developer tests the wrong patch fails (PatchDiff's), run here by themselves: on the patch, then on the old
    code. One that fails on the patch and passes on the old code proves the patch wrong once llmproof runs it (as
    _broken does); any other can't, wherever llmproof looks. Reported, never counted: {test: {"patch": outcome, "old":
    outcome}}. A test the tree doesn't have stops pytest before it runs any, so a file's tests left without an outcome
    run alone."""
    ends = time.monotonic() + limit
    runs: dict = {test: {} for test in tests}

    def outcomes(selected: list) -> tuple[dict, str]:
        left = ends - time.monotonic()
        if left < 5:
            return {}, ""
        # --color=no: a project's own settings may turn colour on (scikit-learn's addopts), and its summary lines
        # then start with escape codes (run 51157346418)
        said, _ = _in_group([TESTBED, "-m", "pytest", "-q", "-rA", "--color=no", "-p", "no:cacheprovider", *selected],
                            int(left))
        said = re.sub(r"\x1b\[[0-9;]*m", "", said)
        return {nodeid: outcome.lower() for outcome, nodeid in _SUMMARY_LINE.findall(said)}, said

    for side in ("patch", "old"):
        if side == "old":
            _git("checkout", "-q", base, "--", ".")
        for file in sorted({test.split("::", 1)[0] for test in tests}):
            group = [test for test in tests if test.split("::", 1)[0] == file]
            found, said = outcomes(group)
            for test in group:
                outcome = found.get(test) or found.get(file)  # "ERROR a.py - ImportError": the file can't be collected
                if outcome is None and len(group) > 1:
                    alone, said = outcomes([test])
                    outcome = alone.get(test) or alone.get(file)
                runs[test][side] = outcome or ("not found" if "not found" in said else "no result" if said else "not run")
    _git("checkout", "-q", "HEAD", "--", ".")
    return runs


def _changed_sources(base: str) -> list[str]:
    files = _git("diff", "--name-only", base, "HEAD", "--", "*.py").stdout.split()
    return [f for f in files if "test" not in Path(f).name and (Path("/testbed") / f).exists()]


def _failing(tests: list) -> list[str]:
    """The tests in ``tests`` that fail or error with no planted bug in place: test ids, and the files
    that fail to collect at all."""
    import re

    text, _ = _in_group([TESTBED, "-m", "pytest", "-q", "-rfE", "--color=no", "--continue-on-collection-errors",
                         "-p", "no:cacheprovider", *tests], LIMIT)
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    return sorted({m.group(1) for m in re.finditer(r"^(?:FAILED|ERROR) (.+?)(?: - .*)?$", text, re.M)})


def _mutmut(base: str, tests: list, out: Path, case: str) -> dict:
    """mutmut 2.4 on the changed lines only (--use-patch-file), with the task's test files as the runner. It
    flags a patch when a mutant of the changed lines survives those tests."""
    import re
    import shlex

    sources = _changed_sources(base)
    if not sources or not tests:
        return {"stopped": "no changed source file, or no test file to run"}
    patch = out / f"{case}.diff"
    patch.write_text(_git("diff", base, "HEAD").stdout, encoding="utf-8")
    (Path("/testbed") / ".mutmut-cache").unlink(missing_ok=True)  # a project may ignore it: never reuse a result
    # mutmut starts only from a clean run of the tests, so the ones that already fail are deselected, as
    # anyone setting mutmut up would do (llmproof leaves them out by itself). They are kept in the result:
    # a test that fails on the wrong patch but passes on the fix is the project's own tests catching it.
    failing = _failing(tests)
    kept = [t for t in tests if t not in failing]  # a file that fails to import is left out whole
    if not kept:
        return {"stopped": "none of the task's test files imports", "already_failing": failing[:100]}
    runner = " ".join([f"{TESTBED} -m pytest -x -q -p no:cacheprovider", *kept,
                       *(f"--deselect {shlex.quote(test)}" for test in failing if "::" in test)])
    # mutmut stops unless it finds the tests, and looks only in ./tests and ./test by default: most of these
    # projects keep theirs inside the package (sympy/core/tests).
    folders = ",".join(sorted({str(Path(t).parent) for t in tests}))
    text, finished = _in_group([TESTBED, "-m", "mutmut", "run", "--paths-to-mutate", ",".join(sources), "--runner",
                                runner, "--use-patch-file", str(patch), "--tests-dir", folders], LIMIT)
    _git("reset", "-q", "--hard")  # mutmut plants each bug in the file itself: one cut short is still there
    found = {"finished": finished, "tail": _plain(text.replace("\r", "\n").strip()[-300:], 300),
             "already_failing": failing[:100]}
    progress = re.findall(r"(\d+)/(\d+)\s+🎉 (\d+)\s+⏰ (\d+)\s+🤔 (\d+)\s+🙁 (\d+)", text)  # its counters, as they last stood
    if progress:
        tried, planted, killed, timed_out, _suspicious, survived = (int(n) for n in progress[-1])
        found.update(planted=planted, tried=tried, killed=killed, timed_out=timed_out, survived=survived)
    elif "2. Checking mutants" in text:
        found.update(planted=0, tried=0, killed=0, timed_out=0, survived=0)  # nothing in the changed lines to mutate
    else:
        found["stopped"] = "mutmut stopped before its planted bugs (see tail)"
    found["flagged"] = found.get("survived", 0) > 0
    return found


def _crosshair(base: str, functions: list) -> dict:
    """CrossHair's diffbehavior on each changed function (up to 6): it searches for an input where the new
    version and the old one differ. The old version sits next to the new as _crosshair_old_<name>.py."""
    import time

    from llmproof.targets import module_name

    modules = {}
    for rel in _changed_sources(base):
        old = _git("show", f"{base}:{rel}")
        if old.returncode != 0:
            continue  # a new file has no old version to compare with
        path = Path("/testbed") / rel
        copy = path.with_name(f"_crosshair_old_{path.stem}.py")
        copy.write_text(old.stdout, encoding="utf-8")
        name, _ = module_name(Path("/testbed"), rel)
        modules[name] = name.rsplit(".", 1)[0] + "._crosshair_old_" + path.stem if "." in name else "_crosshair_old_" + path.stem
    differ, compared, started = [], 0, time.monotonic()
    for function in functions[:6]:
        module = max((m for m in modules if function.startswith(m + ".")), key=len, default=None)
        if module is None or time.monotonic() - started > LIMIT:
            continue
        old_function = modules[module] + function[len(module):]
        try:
            run = subprocess.run([TESTBED, "-m", "crosshair", "diffbehavior", function, old_function,
                                  "--per_condition_timeout", "4", "--max_uninteresting_iterations", "40"],
                                 cwd="/testbed", capture_output=True, text=True, timeout=60)
            text = run.stdout + run.stderr
        except subprocess.TimeoutExpired:
            continue
        compared += 1
        if "Given:" in text:
            differ.append({"function": function, "example": " ".join(text.split())[:300]})
    return {"compared": compared, "differ": differ, "flagged": bool(differ)}


# ---------------------------------------------------------------- the table

def _plain(text: str, limit: int = 80) -> str:
    """Text from a check, made safe for a Markdown table cell inside a code span."""
    return " ".join(str(text).split()).replace("`", "'").replace("|", "/")[:limit]


LABELS = {"llmproof": "llmproof", "mutmut": "mutmut", "crosshair": "CrossHair"}


def _mark(tool: str, c: dict) -> str:
    """One tool on one case, in a table cell."""
    if not c or c.get("stopped"):
        return "stopped"
    if tool == "llmproof":
        kinds = ", ".join(sorted({f["kind"] for f in c.get("findings", [])}))
        return f"proof ({kinds})" if c.get("flagged") else "-"
    if tool == "mutmut":
        return f"{c.get('survived', 0)} of {c.get('planted', '?')} survived" if c.get("flagged") else \
            f"- ({c.get('planted', 0)} planted)"
    return f"{len(c.get('differ', []))} differ" if c.get("flagged") else f"- ({c.get('compared', 0)} compared)"


def _examples_summary(ran: list) -> list:
    """What the issue's own example did (--task-examples): reported apart, never counted. On an accepted fix, an
    example "left as it was" is a false alarm; on a wrong patch, a catch."""
    pairs = [((r["cases"]["wrong"].get("llmproof") or {}).get("examples") or {},
              (r["cases"]["fix"].get("llmproof") or {}).get("examples") or {}) for r in ran]
    if not any(w or f for w, f in pairs):
        return []
    def count(side: int, key: str, what: str) -> str:
        n = sum(1 for pair in pairs if pair[side].get(key))
        return f"{n} {what}" + ("" if n == 1 else "es" if what.endswith(("patch", "fix")) else "s")

    ran_on = sum(1 for _, f in pairs if f.get("state") == "ran")
    return ["", f"Task examples (reported, never counted): the issue shows an example llmproof ran on {ran_on} of "
                f"{len(ran)} tasks. Left as it was: {count(0, 'leaves_it', 'wrong patch')}, "
                f"{count(1, 'leaves_it', 'accepted fix')}. Gives what the issue shows: "
                f"{count(1, 'confirmed', 'accepted fix')}, {count(0, 'confirmed', 'wrong patch')}."]


GAPS = {"untested", "weak-tests"}  # findings about the project's tests, not about what the change does


def _kinds_summary(ran: list) -> list:
    """llmproof's flags split by what they prove: a behaviour change (a test that fails on the patch), or only a
    gap in the project's own tests, which is as true of an accepted fix as of a wrong patch."""
    def split(case: str) -> tuple[int, int]:
        kinds = [{f.get("kind") for f in (r["cases"][case].get("llmproof") or {}).get("findings") or []} for r in ran]
        return sum(1 for k in kinds if k - GAPS), sum(1 for k in kinds if k and not k - GAPS)
    (wb, wg), (fb, fg) = split("wrong"), split("fix")
    return ["", f"llmproof's flags by what they prove: a behaviour change on {wb} wrong patches and {fb} accepted "
                f"fixes; only gaps in the project's own tests (untested, weak-tests) on {wg} wrong patches and {fg} "
                "accepted fixes."]


def _found(f: dict) -> str:
    """One finding in the case-by-case details. A test the change breaks is named, with the place of its file among
    the other test files llmproof ran (--related-tests), if it was found there."""
    text = f"{f.get('kind')} `{_plain(f.get('function', ''), 80)}`"
    if f.get("kind") != "breaks":
        return text
    where = " ".join(str(x.get("text", "")) for x in f.get("facts") or [] if isinstance(x, dict) and x.get("label") == "found in")
    rank = re.search(r"file (\d+) of the (\d+) other test files", where)
    return text + f" (`{_plain(f.get('input', ''), 120)}`" + (f", file {rank[1]} of {rank[2]}" if rank else "") + ")"


def _details(ran: list) -> list:
    """Each case's llmproof findings and first notes, folded away under the table: what to read when a case
    is missed or flagged, without downloading the run's results."""
    lines = ["", "<details><summary>llmproof, case by case: its findings and first notes</summary>", ""]
    for r in ran:
        for case in ("wrong", "fix"):
            c = r["cases"][case].get("llmproof") or {}
            stats = c.get("stats") or {}
            found = "; ".join(_found(f) for f in c.get("findings") or [])
            swept = (stats.get("phases") or {}).get("related tests")
            notes = "; ".join(f"`{_plain(n, 220)}`" for n in (c.get("notes") or [])[:4])
            asked = "; ".join(f"`{_plain(i.get('call', ''), 80)}` (the intent names `{_plain(i.get('matched', ''), 40)}`)"
                              for i in (c.get("intended") or [])[:3])
            lines.append(f"- **{r['task']}** ({case}): {_plain(c.get('verdict') or 'stopped', 20)}, "
                         f"{stats.get('functions', 0)} functions, {stats.get('inputs', 0)} inputs"
                         + (f", {stats['dropped']} dropped (their tests didn't behave as found)"
                            if stats.get("dropped") else "")
                         + (f", {stats['unreached']} changed lines no input ran" if stats.get("unreached") else "")
                         + (f", {stats['captured']} inputs from its tests' calls" if stats.get("captured") else "")
                         + (f", {stats['related']} other test files run" + (f" in {swept:.0f} s" if swept else "")
                            if stats.get("related") else "")
                         + (", tests' calls not written down, by argument type: " + ", ".join(
                             f"{_plain(name, 30)} {count}" for name, count in sorted(
                                 stats["unwritten"].items(), key=lambda item: (-item[1], item[0]))[:4])
                            if stats.get("unwritten") else "")
                         + (f", search reached {stats.get('searched', 0)} of {stats['search_goals']} in "
                            f"{stats.get('search_tries', 0)} tries" if stats.get("search_goals") else "")
                         + (f", search not run in {stats['search_skipped']} functions" if stats.get("search_skipped")
                            else "")
                         + (f"; found {found}" if found else "") + (f"; asked for, not counted: {asked}" if asked else "")
                         + (f"; notes {notes}" if notes else ""))
    return lines + ["", "</details>"]


def _place(test: str, r: dict) -> tuple[str, str]:
    """Where one developer test a wrong patch fails was, for llmproof's check of it: (kind, text). Of one it ran and
    left out, why too (its stats' left_out): "fails on the old code too" beside a test that, run by itself here,
    passes on the old code says where llmproof went wrong."""
    c = r["cases"]["wrong"].get("llmproof") or {}
    stats = c.get("stats") or {}
    if any(f.get("kind") == "breaks" and f.get("input") == test for f in c.get("findings") or []):
        return "proven", "proven"
    left = stats.get("left_out") if isinstance(stats.get("left_out"), dict) else {}
    kind, text = _where(test, list(r.get("tests") or []), stats)
    return kind, text + (f", left out: {_plain(left[test], 120)}" if test in left else "")


def _where(test: str, given: list, stats: dict) -> tuple[str, str]:
    """The file a developer test llmproof didn't prove is in, for its check: (kind, text)."""
    ran, unrun = list(stats.get("related_files") or []), list(stats.get("related_unrun") or [])
    file = str(test).split("::", 1)[0]
    if file in given:
        return "given", "in the fix's test files"
    if file in ran:
        return "ran", f"in file {ran.index(file) + 1} of the {len(ran)} other test files run"
    if file in unrun:
        return "unrun", "in a file chosen, not run"
    if not (ran or unrun or "related tests" in (stats.get("phases") or {})):
        return "untried", "where no other test files were tried"
    return "unchosen", "in a file not chosen"


def _alone(run: dict) -> str:
    """What one developer test did when the check ran it by itself (_developer_runs), on the patch and the old code."""
    if not run:
        return ""
    if run.get("patch") == "failed" and run.get("old") == "passed":
        return " (here it fails on the patch and passes on the old code)"
    return f" (here: {_plain(run.get('patch', 'not run'), 20)} on the patch, {_plain(run.get('old', 'not run'), 20)} " \
           "on the old code)"


def _developer_summary(ran: list) -> list:
    """Where each developer test a wrong patch fails (PatchDiff's, at most 8 a patch) was, for llmproof: proven; in
    the fix's own test files, which the check hands it; in another test file it ran; in one it chose and had no time
    for; in one it didn't choose; or in a check that tried no other test files. Then what each did run by itself: only
    one that fails on the patch and passes on the old code can be proof. What to improve, when a wrong patch is missed
    (22 December: 15 of 27 had no proof)."""
    cases = [r for r in ran if r.get("developer")]
    if not cases:
        return []
    lines, tally = [], dict.fromkeys(("proven", "given", "ran", "unrun", "unchosen", "untried"), 0)
    alone = [(r.get("developer_runs") or {}).get(test) for r in cases for test in r["developer"]]
    for r in cases:
        places = [(test, *_place(test, r)) for test in r["developer"]]
        for _, kind, _ in places:
            tally[kind] += 1
        lines.append(f"- **{r['task']}**: " + "; ".join(
            f"`{_plain(test, 160)}` {text}{_alone((r.get('developer_runs') or {}).get(test) or {})}"
            for test, _, text in places))
    proof = sum(1 for run in alone if run and run.get("patch") == "failed" and run.get("old") == "passed")
    return ["", "<details><summary>Where the developer tests each wrong patch fails were</summary>", "",
            f"Of the {sum(tally.values())} developer tests the wrong patches fail (at most 8 a patch): {tally['proven']} "
            f"proven by llmproof, {tally['given']} in the fix's own test files (which the check runs), {tally['ran']} in "
            f"other test files it ran, {tally['unrun']} in files it chose but had no time for, {tally['unchosen']} in "
            f"files it didn't choose, {tally['untried']} in checks that tried no other test files."
            + (f" Run by themselves here, {proof} of {sum(1 for run in alone if run)} failed on the patch and passed on "
               "the old code, as llmproof's proof that a change breaks a test needs." if any(alone) else ""), "",
            *lines, "", "</details>"]


def summary(folder: Path) -> str:
    """For each tool: the wrong patches it flags, the accepted fixes it flags (each one a false alarm,
    unless a person reads it as a true statement about the fix), and its time per case."""
    results = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.rglob("result.json"))]
    ran = [r for r in results if not r.get("stopped")
           and all(isinstance(r.get("cases", {}).get(c), dict) and "llmproof" in r["cases"][c] for c in ("fix", "wrong"))]
    tools = [t for t in LABELS if any(t in r["cases"]["wrong"] for r in ran)]
    lines = [f"{len(results)} wrong patches, each with its accepted fix; {len(ran)} ran both.", "",
             "| Tool | Wrong patches flagged | Accepted fixes flagged | Median time per case | Stopped or out of time |",
             "|---|---|---|---|---|"]
    for tool in tools:
        pairs = [(r["cases"]["wrong"].get(tool) or {}, r["cases"]["fix"].get(tool) or {}) for r in ran]
        times = sorted(c.get("seconds", 0) for pair in pairs for c in pair if c)
        stopped = sum(1 for pair in pairs for c in pair if not c or c.get("stopped") or c.get("finished") is False)
        lines.append(f"| {LABELS[tool]} | {sum(1 for w, _ in pairs if w.get('flagged'))} of {len(ran)} | "
                     f"{sum(1 for _, f in pairs if f.get('flagged'))} of {len(ran)} | "
                     f"{times[len(times) // 2] if times else 0:.0f} s | {stopped} |")
    if "llmproof" in tools:
        lines += _kinds_summary(ran)
    lines += _examples_summary(ran)
    lines += ["", "| Task | Why it is wrong | " + " | ".join(f"{LABELS[t]}: wrong / fix" for t in tools) + " |",
              "|---|---|" + "---|" * len(tools)]
    for r in results:
        if r not in ran:
            why = r.get("stopped") or "a patch did not apply"
            lines.append(f"| {r['task']} | {r['why']} | not run: `{_plain(why)}` |" + " |" * (len(tools) - 1))
            continue
        cells = [" / ".join(_mark(tool, r["cases"][case].get(tool) or {}) for case in ("wrong", "fix")) for tool in tools]
        lines.append(f"| {r['task']} | {r['why']} | " + " | ".join(cells) + " |")
    if "llmproof" in tools and ran:
        lines += _details(ran) + _developer_summary(ran)
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> None:
    command, *rest = argv
    if command == "fetch":
        fetch(Path(rest[0]))
    elif command == "explore":
        explore(Path(rest[0]))
    elif command == "select":
        count = int(rest[rest.index("--count") + 1]) if "--count" in rest else 30
        only = {name.strip() for name in rest[rest.index("--only") + 1].split(",") if name.strip()} \
            if "--only" in rest else set()
        print(json.dumps(select(Path(rest[0]), count, only or None)))
    elif command == "matrix":
        print(matrix(Path(rest[0])))
    elif command == "check":
        check(int(rest[0]), Path(rest[1]), Path(rest[2]), Path(rest[3]), *rest[4:5])
    elif command == "inside":
        inside(Path(rest[0]), Path(rest[1]))
    elif command == "summary":
        print(summary(Path(rest[0])))
    else:
        sys.exit(f"unknown command {command!r}")


if __name__ == "__main__":
    main(sys.argv[1:])
