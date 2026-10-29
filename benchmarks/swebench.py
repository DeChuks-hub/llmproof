"""The public benchmark: llmproof on SWE-bench patches that pass the official tests but are wrong.

PatchDiff ("Are 'Solved Issues' in SWE-bench Really Solved Correctly?", Wang et al., 2025) ran
three agents' plausible patches, the ones SWE-bench Verified counts as solved, against all of
their projects' developer tests and against differential tests. Its released results say which of
those patches are wrong. This script takes a sample of them, each with its accepted fix as the
correct case, and runs llmproof on both in SWE-bench's own containers.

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
import subprocess
import sys
import urllib.request
from pathlib import Path

PATCHDIFF = "https://zenodo.org/records/17074796/files/PatchDiff_0908.7z?download=1"
PREDS = "https://raw.githubusercontent.com/ZJU-CTAG/PatchDiff/main/data/tool_results/{tool}/all_preds.jsonl"
TOOLS = ("20241029_OpenHands-CodeAct-2.1-sonnet-20241022_verified",
         "20241221_codestory_midwit_claude-3-5-sonnet_swe-search", "20250110_learn_by_interact_claude3.5")
ROWS = ("https://datasets-server.huggingface.co/rows?dataset=princeton-nlp%2FSWE-bench_Verified&config=default"
        "&split=test&offset={offset}&length=100")


def _get(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=300) as response, open(dest, "wb") as fh:  # noqa: S310 (fixed URLs)
        while chunk := response.read(1 << 20):
            fh.write(chunk)
    return dest


def fetch(folder: Path) -> None:
    """PatchDiff's released results, the three agents' patches, and SWE-bench Verified."""
    archive = _get(PATCHDIFF, folder / "patchdiff.7z")
    subprocess.run(["7z", "x", "-y", f"-o{folder / 'patchdiff'}", str(archive)], check=True,
                   stdout=subprocess.DEVNULL)
    for tool in TOOLS:
        _get(PREDS.format(tool=tool), folder / "preds" / f"{tool}.jsonl")
    rows = []
    for offset in range(0, 500, 100):
        with urllib.request.urlopen(ROWS.format(offset=offset), timeout=120) as response:  # noqa: S310
            rows += [r["row"] for r in json.load(response)["rows"]]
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


def _strip_scratch(patch: str) -> str:
    """The patch without new files at the repository's root: the scripts an agent writes to reproduce
    the issue (reproduce.py), which are no part of its fix."""
    sections = ["diff --git" + s for s in patch.split("diff --git")[1:]]
    kept = [s for s in sections if not ("--- /dev/null" in s and "/" not in s.split("\n", 1)[0].split(" b/")[-1])]
    return "".join(kept)


def select(folder: Path, count: int) -> list[dict]:
    """``count`` wrong patches, taking turns between projects so no one project dominates, each with
    everything its check needs: the agent's patch, the accepted fix, the issue and the test files."""
    rows = {r["instance_id"]: r for r in json.loads((folder / "verified.json").read_text(encoding="utf-8"))}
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
            "base": row["base_commit"], "version": row["version"], "fix": row["patch"], "wrong": patch,
            "issue": row["problem_statement"][:4000], "tests": tests})
    chosen = []
    while len(chosen) < count and any(by_repo.values()):
        for repo in sorted(by_repo):
            if by_repo[repo] and len(chosen) < count:
                chosen.append(by_repo[repo].pop(0))
    return chosen


def matrix(pilot: Path) -> str:
    return json.dumps([{"task": t["id"], "slot": n} for n, t in enumerate(json.loads(pilot.read_text(encoding="utf-8")))])


# ---------------------------------------------------------------- checking one patch

IMAGE = "swebench/sweb.eval.x86_64.{}:latest"  # SWE-bench's own image for the task, from Docker Hub
TESTBED = "/opt/miniconda3/envs/testbed/bin/python"


def check(slot: int, pilot: Path, bundle: Path, out: Path) -> None:
    """Run llmproof on the accepted fix and on the wrong patch, inside the task's SWE-bench container,
    with no network. Writes out/result.json."""
    task = json.loads(pilot.read_text(encoding="utf-8"))[slot]
    out.mkdir(parents=True, exist_ok=True)
    (out / "task.json").write_text(json.dumps(task), encoding="utf-8")
    image = IMAGE.format(task["instance"].replace("__", "_1776_").lower())
    pulled = subprocess.run(["docker", "pull", "-q", image], capture_output=True, text=True, timeout=900)
    if pulled.returncode != 0:
        result = {"task": task["id"], "stopped": f"no image: {pulled.stderr.strip()[-300:]}"}
    else:
        subprocess.run(["docker", "run", "--rm", "--network", "none", "-v", f"{bundle.resolve()}:/bundle:ro",
                        "-v", f"{out.resolve()}:/work", image, "/opt/miniconda3/bin/python", "/bundle/swebench.py",
                        "inside", "/work/task.json", "/work"], timeout=2400, check=False)
        found = out / "inside.json"
        result = json.loads(found.read_text(encoding="utf-8")) if found.exists() else {"stopped": "the container stopped"}
        result["task"] = task["id"]
    for key in ("tool", "instance", "repo", "why"):
        result[key] = task[key]
    (out / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps({k: result.get(k) for k in ("task", "stopped")}))


def _git(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", "/testbed", "-c", "user.email=bench@llmproof", "-c", "user.name=bench", *args],
                          input=stdin, capture_output=True, text=True, timeout=600)


def inside(task_path: Path, out: Path) -> None:
    """In the container: install llmproof (no network: from the bundle), then for each case reset the
    repository to the task's base, apply the patch, commit it, and run llmproof against the base."""
    import time

    task = json.loads(task_path.read_text(encoding="utf-8"))
    wheel = next(Path("/bundle").glob("llmproof-*.whl"))
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--no-index", "--no-deps", str(wheel)], check=True)
    version = subprocess.run([TESTBED, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
                             capture_output=True, text=True).stdout.strip()
    result = {"python": version, "cases": {}}
    if tuple(int(p) for p in version.split(".")) < (3, 9):
        result["stopped"] = f"the task's Python is {version}; llmproof needs 3.9 or later"
        (out / "inside.json").write_text(json.dumps(result), encoding="utf-8")
        return
    if subprocess.run([TESTBED, "-c", "import pytest"], capture_output=True).returncode != 0:
        # SWE-bench's sympy environments run tests with sympy's own runner; llmproof runs them with pytest.
        # The base Python's pip installs into the task's environment: that environment's own pip can be too
        # old to read the wheels' metadata.
        pip = subprocess.run([sys.executable, "-m", "pip", "--python", TESTBED, "install", "--no-index",
                              "--find-links", "/bundle/wheels", "pytest"], capture_output=True, text=True, timeout=600)
        ok = subprocess.run([TESTBED, "-c", "import pytest"], capture_output=True).returncode == 0
        result["installed"] = "pytest" if ok else f"pytest failed: {(pip.stderr or pip.stdout).strip()[-400:]}"
    base = _git("rev-parse", "HEAD").stdout.strip()
    tests = [t for t in task["tests"] if (Path("/testbed") / t).exists()]
    for case in ("fix", "wrong"):
        _git("reset", "-q", "--hard", base)
        _git("clean", "-q", "-f", "-d")
        applied = _git("apply", "--whitespace=nowarn", "-", stdin=task[case])
        if applied.returncode != 0:
            result["cases"][case] = {"stopped": f"the patch does not apply: {applied.stderr.strip()[-300:]}"}
            continue
        _git("add", "-A")
        _git("commit", "-q", "-m", case)
        report = out / f"{case}.json"
        argv = [sys.executable, "-m", "llmproof", "check", "/testbed", "--base", base, "--intent", task["issue"], "--python", TESTBED,
                "--json-out", str(report), "--max-functions", "10", "--examples", "100", "--budget", "240",
                "--suite-timeout", "240", "--quiet"]
        for t in tests:
            argv += ["--tests", t]
        started = time.monotonic()
        run = subprocess.run(argv, capture_output=True, text=True, timeout=900)
        case_result = {"seconds": round(time.monotonic() - started, 1), "exit": run.returncode}
        if report.exists():
            data = json.loads(report.read_text(encoding="utf-8"))
            case_result.update(verdict=data.get("verdict"), stats=data.get("stats"), notes=data.get("notes", [])[:8],
                               findings=[{k: f.get(k) for k in ("kind", "function", "input", "expected", "actual")}
                                         for f in data.get("findings", [])])
        else:
            case_result["stopped"] = (run.stderr or run.stdout).strip()[-500:]
        result["cases"][case] = case_result
    (out / "inside.json").write_text(json.dumps(result), encoding="utf-8")


# ---------------------------------------------------------------- the table

def _plain(text: str, limit: int = 80) -> str:
    """Text from a check, made safe for a Markdown table cell inside a code span."""
    return " ".join(str(text).split()).replace("`", "'").replace("|", "/")[:limit]


def summary(folder: Path) -> str:
    results = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.rglob("result.json"))]
    ran = [r for r in results if not r.get("stopped") and all(r["cases"].get(c, {}).get("verdict") for c in ("fix", "wrong"))]
    caught = [r for r in ran if r["cases"]["wrong"]["verdict"] == "proven"]
    alarms = [r for r in ran if r["cases"]["fix"]["verdict"] == "proven"]
    seconds = sorted(c["seconds"] for r in ran for c in r["cases"].values())
    lines = ["| | |", "|---|---|",
             f"| Patches | {len(results)} wrong patches, each with its accepted fix; {len(ran)} ran both |",
             f"| Wrong patches with proof | {len(caught)} of {len(ran)} |",
             f"| Accepted fixes with proof | {len(alarms)} of {len(ran)} (each one read by hand: an asked-for change, "
             "or a false alarm) |",
             f"| Time per check | median {seconds[len(seconds) // 2] if seconds else 0:.0f} s, slowest "
             f"{seconds[-1] if seconds else 0:.0f} s |", "",
             "| Task | Why it is wrong | Wrong patch | Accepted fix |", "|---|---|---|---|"]
    for r in results:
        cells = []
        for case in ("wrong", "fix"):
            c = r.get("cases", {}).get(case, {})
            kinds = ", ".join(sorted({f["kind"] for f in c.get("findings", [])}))
            cells.append(f"{(c.get('verdict') or 'stopped').upper()}{f' ({kinds})' if kinds else ''}")
        lines.append(f"| {r['task']} | {r['why']} | {cells[0]} | {cells[1]} |" if not r.get("stopped")
                     else f"| {r['task']} | {r['why']} | not run: `{_plain(r['stopped'])}` | |")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    command, *rest = sys.argv[1:]
    if command == "fetch":
        fetch(Path(rest[0]))
    elif command == "explore":
        explore(Path(rest[0]))
    elif command == "select":
        print(json.dumps(select(Path(rest[0]), int(rest[rest.index("--count") + 1]) if "--count" in rest else 30)))
    elif command == "matrix":
        print(matrix(Path(rest[0])))
    elif command == "check":
        check(int(rest[0]), Path(rest[1]), Path(rest[2]), Path(rest[3]))
    elif command == "inside":
        inside(Path(rest[0]), Path(rest[1]))
    elif command == "summary":
        print(summary(Path(rest[0])))
    else:
        sys.exit(f"unknown command {command!r}")
