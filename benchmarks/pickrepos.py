"""Pick public JavaScript/TypeScript or Go repositories with AI-written commits for real-repos.json, by fixed rules.

    python benchmarks/pickrepos.py LANGUAGE --want N --work DIR [--exclude benchmarks/real-repos.json]

LANGUAGE is javascript or go. This runs in .github/workflows/pick-repos.yml, with the workflow's token, which can
only read. It searches GitHub, reads repositories' metadata, and clones the candidates without checking them out,
to read their files. Nothing from a repository runs: TypeScript's own parser (jsfunctions.mjs) and Go's go/parser
(llmproof's _goparse.go) read the changed files. The rules, applied in order, so the set isn't hand-chosen:

1. Found by GitHub search: merged pull requests opened by Copilot's coding agent or by Devin, in repositories
   GitHub counts as TypeScript or JavaScript (or Go).
2. Kept if the repository is public, not archived or a fork, has at least 10 stars, is at most 30 MB, has test
   files, and has no browser, phone, GPU or machine-learning stack among its dependencies.
3. The commit: the newest of those pull requests whose merge commit changes the code of an existing function
   llmproof checks, in a non-test source file: for JavaScript and TypeScript, an exported function or a method of
   an exported class, in a .js, .mjs, .cjs, .ts, .mts or .cts file; for Go, a function that isn't a method.
   Comments and layout don't count, nor do files a tool built (minified, compiled or generated), which llmproof
   leaves out too.
4. The N with the most stars.

It prints the picks as entries for real-repos.json, and each candidate it left out with why.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from llmproof import goengine, jsengine

HERE = Path(__file__).resolve().parent
AUTHORS = {"app/copilot-swe-agent": "copilot agent", "app/devin-ai-integration": "devin"}
GITHUB_LANGUAGES = {"javascript": ("TypeScript", "JavaScript"), "go": ("Go",)}
MIN_STARS, MAX_KB = 10, 30 * 1024
PULLS_PER_REPO, FILES_PER_PULL = 5, 8  # how far rule 3 looks in one repository
TESTS = {"javascript": re.compile(r"(^|/)(__tests__|tests?|spec)/|\.(test|spec)\.[cm]?[jt]sx?$"),
         "go": re.compile(r"_test\.go$")}
# Dependencies that bring a browser, a phone, a GPU or a model: installing them costs too many minutes
HEAVY = {"javascript": re.compile(r"electron|playwright|@playwright/test|puppeteer(-core)?|cypress|selenium-webdriver|"
                                  r"webdriverio|react-native|expo|@tensorflow/.+|onnxruntime(-node|-web)?|"
                                  r"@xenova/transformers|@huggingface/transformers|@mediapipe/.+"),
         "go": re.compile(r"github\.com/(chromedp/chromedp|go-rod/rod|playwright-community/playwright-go|"
                          r"tebeka/selenium|tensorflow/tensorflow|wailsapp/wails(/v\d+)?)|gorgonia\.org/gorgonia|"
                          r"fyne\.io/fyne(/v\d+)?|gioui\.org")}
SEARCH = """
query($q: String!, $after: String) {
  search(query: $q, type: ISSUE, first: 100, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest { number title mergedAt mergeCommit { oid }
      repository { nameWithOwner stargazerCount diskUsage isArchived isFork isPrivate primaryLanguage { name } } } }
  }
}"""


def graphql(token: str, query: str, variables: dict) -> dict:
    body = json.dumps({"query": query, "variables": variables}).encode()
    request = urllib.request.Request("https://api.github.com/graphql", data=body, headers={
        "Authorization": f"bearer {token}", "Content-Type": "application/json", "User-Agent": "llmproof-pick-repos"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                data = json.load(response)
            if not data.get("errors"):
                return data["data"]
            problem = str(data["errors"])[:300]
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            problem = str(exc)
        time.sleep(15 * (attempt + 1))
    raise SystemExit(f"GitHub's search failed: {problem}")


def search(token: str, language: str, pages: int = 10) -> list[dict]:
    """Rule 1: the merged pull requests each agent opened in repositories of the language, newest first."""
    found = []
    for author, tool in AUTHORS.items():
        for github_language in GITHUB_LANGUAGES[language]:
            after = None
            for _ in range(pages):
                q = f"is:pr is:merged author:{author} language:{github_language} sort:created-desc"
                result = graphql(token, SEARCH, {"q": q, "after": after})["search"]
                found += [dict(node, tool=tool) for node in result["nodes"] if node.get("repository")]
                if not result["pageInfo"]["hasNextPage"]:
                    break
                after = result["pageInfo"]["endCursor"]
    return found


def by_repository(pulls: list[dict], exclude: set[str]) -> list[tuple[dict, list[dict]]]:
    """(repository, its pull requests, newest merged first), the repositories with the most stars first."""
    grouped: dict[str, tuple[dict, list[dict]]] = {}
    for pull in pulls:
        repo = pull["repository"]
        if repo["nameWithOwner"].lower() in exclude or not (pull.get("mergeCommit") or {}).get("oid"):
            continue
        grouped.setdefault(repo["nameWithOwner"], (repo, []))[1].append(pull)
    for _, prs in grouped.values():
        prs.sort(key=lambda p: p.get("mergedAt") or "", reverse=True)
    return sorted(grouped.values(), key=lambda item: -item[0]["stargazerCount"])


def left_out_by_metadata(repo: dict, language: str) -> str | None:
    """Rule 2, as far as GitHub's metadata answers it; None when the repository may stay."""
    if repo["isPrivate"] or repo["isArchived"] or repo["isFork"]:
        return "private, archived or a fork"
    if repo["stargazerCount"] < MIN_STARS:
        return f"{repo['stargazerCount']} stars"
    if repo["diskUsage"] > MAX_KB:
        return f"{repo['diskUsage'] // 1024} MB"
    if (repo.get("primaryLanguage") or {}).get("name") not in GITHUB_LANGUAGES[language]:
        return f"mostly {(repo.get('primaryLanguage') or {}).get('name')}"
    return None


def git(folder: Path, *args: str, timeout: float = 120) -> str | None:
    try:
        done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None
    return done.stdout if done.returncode == 0 else None


def heavy(names: list[str], language: str) -> list[str]:
    return sorted(name for name in names if HEAVY[language].fullmatch(name))


def dependencies(folder: Path, language: str) -> list[str]:
    """The names of what the repository's manifest at its default branch depends on."""
    if language == "javascript":
        try:
            manifest = json.loads(git(folder, "show", "HEAD:package.json") or "{}")
        except ValueError:
            return []
        tables = [manifest.get(key) for key in ("dependencies", "devDependencies", "peerDependencies",
                                                "optionalDependencies")]
        return [name for table in tables if isinstance(table, dict) for name in table]
    text = git(folder, "show", "HEAD:go.mod") or ""
    return re.findall(r"^\s*(?:require\s+)?([a-z0-9.-]+\.[a-z]+/\S+)\s+v\S+", text, re.M)


def _go_text(lines: list[str], start: int, end: int) -> str:
    """A Go function's code without its comment lines or layout."""
    kept = [line.split("//")[0] if "//" in line and '"' not in line else line for line in lines[start - 1:end]]
    return " ".join(" ".join(kept).split())


class Reader:
    """Reads the functions of files given as text, with TypeScript's parser or llmproof's Go reader."""

    def __init__(self, language: str, work: Path):
        self.language, self.work = language, work
        self.go_reader: Path | None = None

    def _go(self) -> Path:
        if self.go_reader is None:
            folder = self.work / "goparse"
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path(goengine.__file__).with_name("_goparse.go"), folder / "main.go")
            subprocess.run(["go", "build", "-o", "goparse", "main.go"], cwd=folder, check=True, timeout=300,
                           capture_output=True)
            self.go_reader = folder / "goparse"
        return self.go_reader

    def functions(self, files: dict[str, str]) -> dict[str, dict[str, str] | None]:
        """{name: text} for each of ``files`` ({path: its text}): None where it couldn't be read."""
        folder = self.work / "read"
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        paths = {}
        for n, (name, text) in enumerate(files.items()):
            paths[name] = folder / f"{n}{Path(name).suffix}"  # the suffix tells the parser what it reads
            paths[name].write_text(text, encoding="utf-8")
        if self.language == "javascript":
            done = subprocess.run(["node", str(HERE / "jsfunctions.mjs"), *map(str, paths.values())],
                                  capture_output=True, text=True, encoding="utf-8", timeout=120)
            found = json.loads(done.stdout or "{}")
        else:  # the Go reader writes its JSON to a file: goparse OUT FILE...
            out = folder / "found.json"
            subprocess.run([str(self._go()), str(out), *map(str, paths.values())], capture_output=True, timeout=120)
            found = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
        out: dict[str, dict[str, str] | None] = {}
        for name, path in paths.items():
            entry = found.get(str(path)) or {}
            if entry.get("error") or "functions" not in entry:
                out[name] = None
            elif self.language == "javascript":
                out[name] = entry["functions"]
            else:
                lines = files[name].splitlines()
                out[name] = {f["name"]: _go_text(lines, f["start"], f["end"]) for f in entry["functions"]
                             if not f.get("receiver") and f["name"] not in ("init", "main")}
        return out


def changed_functions(folder: Path, commit: str, language: str, reader: Reader) -> list[str]:
    """Rule 3 for one commit: path::name for each existing function llmproof checks whose code it changes."""
    parent = (git(folder, "rev-parse", f"{commit}~1") or "").strip()
    names = (git(folder, "diff", "--name-only", parent, commit) or "").split() if parent else []
    engine = jsengine if language == "javascript" else goengine
    is_source = engine.is_source
    sources = [name for name in names if is_source(name)][:FILES_PER_PULL]
    found = []
    for name in sources:
        old, new = git(folder, "show", f"{parent}:{name}"), git(folder, "show", f"{commit}:{name}")
        if old is None or new is None:
            continue  # a new file, or a deleted one: no existing function to change
        if engine.machine_made(new):
            continue  # a bundle, compiled output or generated code: llmproof leaves it out, and checks its source
        read = reader.functions({"old" + Path(name).suffix: old, "new" + Path(name).suffix: new})
        before, after = read["old" + Path(name).suffix], read["new" + Path(name).suffix]
        if before is None or after is None:
            continue
        found += [f"{name}::{fn}" for fn in after if fn in before and before[fn] != after[fn]]
    return found


def pick(token: str, language: str, want: int, work: Path, exclude: set[str]) -> tuple[list[dict], list[tuple]]:
    reader = Reader(language, work)
    picks: list[dict] = []
    left_out: list[tuple[str, int, str]] = []
    for repo, pulls in by_repository(search(token, language), exclude):
        if len(picks) >= want:
            break
        name = repo["nameWithOwner"]
        why = left_out_by_metadata(repo, language) or ""
        if why:
            left_out.append((name, repo["stargazerCount"], why))
            continue
        folder = work / "repos" / name.replace("/", "--")
        shutil.rmtree(folder, ignore_errors=True)
        if git(work, "clone", "--quiet", "--filter=blob:none", "--no-checkout", f"https://github.com/{name}.git",
               str(folder), timeout=300) is None:
            left_out.append((name, repo["stargazerCount"], "could not be cloned"))
            continue
        files = (git(folder, "ls-tree", "-r", "--name-only", "HEAD") or "").splitlines()
        stack = heavy(dependencies(folder, language), language)
        if not any(TESTS[language].search(f) for f in files):
            why = "no test files"
        elif stack:
            why = "depends on " + ", ".join(stack[:3])
        else:
            for pull in pulls[:PULLS_PER_REPO]:
                commit = pull["mergeCommit"]["oid"]
                changed = changed_functions(folder, commit, language, reader)
                if changed:
                    picks.append({
                        "id": name.lower().replace("/", "--"), "batch": 0, "repo": name, "commit": commit,
                        "python": "3.12", "language": language, "tool": pull["tool"], "stars": repo["stargazerCount"],
                        "date": datetime.date.today().isoformat(), "title": pull["title"][:200],
                        "changed": changed[:10], "pr": pull["number"]})
                    break
            else:
                why = f"none of its newest {min(len(pulls), PULLS_PER_REPO)} agent pull requests changes an existing " \
                      "function llmproof checks"
        if not picks or picks[-1]["repo"] != name:
            left_out.append((name, repo["stargazerCount"], why))
        shutil.rmtree(folder, ignore_errors=True)
    return picks, left_out


def _fence(text: str) -> str:
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def report(picks: list[dict], left_out: list[tuple], language: str) -> str:
    sys.path.insert(0, str(HERE))
    from realrepos import _cell  # the same escaping the results tables use: these names come from strangers

    block = json.dumps(picks, indent=1, ensure_ascii=False)
    fence = _fence(block)
    lines = [f"## {len(picks)} {language} repositories picked", "", f"{fence}json", block, fence, "",
             "| Left out | Stars | Why |", "|---|---|---|"]
    lines += [f"| {_cell(name, 100)} | {stars} | {_cell(why, 160)} |" for name, stars, why in left_out[:60]]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Pick repositories with AI-written commits, by fixed rules.")
    parser.add_argument("language", choices=sorted(GITHUB_LANGUAGES))
    parser.add_argument("--want", type=int, default=10)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--exclude", type=Path, default=HERE / "real-repos.json")
    args = parser.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN") or ""
    if not token:
        raise SystemExit("GITHUB_TOKEN is not set: GitHub's GraphQL search needs a token (the workflow's will do)")
    exclude = {entry["repo"].lower() for entry in json.loads(args.exclude.read_text(encoding="utf-8"))["repos"]}
    args.work.mkdir(parents=True, exist_ok=True)
    picks, left_out = pick(token, args.language, args.want, args.work, exclude)
    text = report(picks, left_out, args.language)
    sys.stdout.write(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
