"""The real-repository runner: its list, its install guesses, and its summary. Nothing here runs a repository."""

from __future__ import annotations

import json
import pathlib
import shutil
import sys
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture
def realrepos(monkeypatch):
    if not (ROOT / "benchmarks" / "realrepos.py").exists():
        pytest.skip("the source archive has no benchmarks")
    monkeypatch.syspath_prepend(str(ROOT / "benchmarks"))
    import realrepos
    return realrepos


def test_the_list_is_four_batches_of_five_repositories_at_pinned_commits(realrepos):
    repos = realrepos.load()
    first = [r for r in repos if "set" not in r]  # the first 20; batches 5 and up are the later sets
    assert len({r["repo"] for r in repos}) == len(repos) and len(first) == 20
    assert [len(realrepos.matrix(batch)) for batch in (1, 2, 3, 4)] == [5, 5, 5, 5]
    assert {r["batch"] for r in repos if r.get("set") == "gallery"} == {5, 6}
    # 22 December, picked by benchmarks/pickrepos.py: ten JavaScript/TypeScript repositories, then ten Go ones
    for language, batches in (("javascript", (7, 8)), ("go", (9, 10))):
        chosen = [r for r in repos if r.get("set") == language]
        assert len(chosen) == 10 and all(r["language"] == language for r in chosen), language
        assert [len(realrepos.matrix(batch)) for batch in batches] == [5, 5]
        assert all(row["language"] == language for batch in batches for row in realrepos.matrix(batch))
    assert all(set(row) == {"id", "repo", "python", "language"} for row in realrepos.matrix(1))
    assert {row["language"] for row in realrepos.matrix(1)} == {"python"}  # an entry that names none is Python


def test_a_few_repositories_can_be_picked_from_any_batch(realrepos):
    ids = [r["id"] for r in realrepos.load()]
    assert [row["id"] for row in realrepos.matrix(1, f"{ids[-1]}, {ids[0]}")] == [ids[0], ids[-1]]
    with pytest.raises(ValueError):
        realrepos.matrix(1, "no-such-repository")


def test_setup_stops_installing_when_its_time_is_up(realrepos, tmp_path, monkeypatch):
    # Found on a real repository: a dependency build that hung once used the job's whole 30 minutes.
    calls = []
    monkeypatch.setattr(realrepos, "_step", lambda record, label, cmd, timeout, cwd=None: calls.append(label) or True)
    record = {"setup": []}
    realrepos._install(record, tmp_path, tmp_path / "venv", "python", [], deadline=time.monotonic() + 10)
    assert calls == [] and [s["run"] for s in record["setup"]] == ["out of time"]


def test_installs_from_an_attempt_that_was_not_kept_are_not_counted(realrepos):
    record = {"id": "a", "outcome": "held", "setup": [{"run": "(not kept) pip install --editable .", "ok": False},
                                                      {"run": "pip install --editable .", "ok": True}]}
    assert realrepos.row(record)["installs_failed"] == []


@pytest.mark.parametrize("key, bad", [("repo", "a/b; curl x"), ("commit", "main"), ("id", "$(id)"),
                                      ("python", "3.12 && x"), ("batch", "1"), ("language", "rust; x")])
def test_an_entry_a_workflow_should_not_see_is_refused(realrepos, tmp_path, key, bad):
    entry = {"id": "x", "repo": "a/b", "commit": "0" * 40, "python": "3.12", "batch": 1}
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps({"repos": [dict(entry, **{key: bad})]}), encoding="utf-8")
    with pytest.raises(ValueError):
        realrepos.load(cases)


def test_a_javascript_checkout_installs_by_its_lockfile_and_a_go_one_downloads_its_modules(realrepos, tmp_path):
    def make(files):
        root = tmp_path / str(len(list(tmp_path.iterdir())))
        for name in files:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text("{}", encoding="utf-8")
        return root
    pnpm = make(["package.json", "pnpm-lock.yaml", "packages/core/package.json"])
    # a workspace member has no lockfile of its own: the root's install covers it
    assert realrepos.node_plan(pnpm, ["packages/core/src/price.ts"]) == [
        (".", [["corepack", "pnpm", "install", "--frozen-lockfile"], ["corepack", "pnpm", "install"]])]
    berry = make(["package.json", "yarn.lock", ".yarnrc.yml"])
    assert realrepos.node_plan(berry)[0][1][0] == ["corepack", "yarn", "install", "--immutable"]
    classic = make(["package.json", "yarn.lock"])
    assert realrepos.node_plan(classic)[0][1][0] == ["corepack", "yarn", "install", "--frozen-lockfile"]
    npm = make(["package.json", "package-lock.json", "web/package.json", "web/package-lock.json"])
    assert realrepos.node_plan(npm, ["web/src/app.ts", "README.md"]) == [
        (".", [["npm", "ci"], ["npm", "install"]]), ("web", [["npm", "ci"], ["npm", "install"]])]
    assert realrepos.node_plan(make(["package.json"])) == [(".", [["npm", "install"]])]
    go = make(["go.mod", "tools/go.mod"])
    assert realrepos.go_plan(go, ["tools/gen/main.go", "docs/x.md"]) == [("tools", [["go", "mod", "download"]])]
    assert realrepos.go_plan(go, ["README.md"]) == [(".", [["go", "mod", "download"]])]


def test_a_javascript_install_that_fails_locked_is_tried_plain_and_stops_when_time_is_up(realrepos, tmp_path,
                                                                                         monkeypatch):
    calls = []
    monkeypatch.setattr(realrepos, "_step", lambda record, label, cmd, timeout, cwd=None: calls.append(label) or
                        cmd[-1] != "ci")
    record = {"setup": []}
    plan = [(".", [["npm", "ci"], ["npm", "install"]]), ("web", [["npm", "ci"], ["npm", "install"]])]
    realrepos._install_other(record, tmp_path, plan, deadline=time.monotonic() + 600)
    assert calls == ["npm ci", "npm install", "(web) npm ci", "(web) npm install"]
    calls.clear()
    realrepos._install_other(record, tmp_path, plan, deadline=time.monotonic() + 10)
    assert calls == [] and record["setup"][-1]["run"] == "out of time"


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib is new in Python 3.11")
def test_the_install_plan_finds_test_extras_groups_and_requirement_files(realrepos, tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "p"\ndependencies = ["requests"]\n'
        '[project.optional-dependencies]\ntest = ["pytest"]\ndocs = ["sphinx"]\n'
        '[dependency-groups]\ndev = ["pytest-cov"]\n'
        '[tool.poetry.group.dev.dependencies]\npython = "^3.9"\npytest-mock = "^3.0"\n', encoding="utf-8")
    (tmp_path / "requirements-dev.txt").write_text("hypothesis\n", encoding="utf-8")
    assert realrepos.install_plan(tmp_path) == [
        ["--editable", ".[test]"], ["--group", "dev"], ["pytest-mock"],
        ["--requirement", "requirements-dev.txt"], ["pytest"]]


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib is new in Python 3.11")
def test_an_extra_named_after_a_changed_folder_is_installed_too(realrepos, tmp_path):
    # Found on a real repository: the changed module needed sqlalchemy, from the project's "fleet" extra.
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "p"\n[project.optional-dependencies]\ndev = ["pytest"]\nfleet = ["sqlalchemy"]\n'
        'docs = ["sphinx"]\n', encoding="utf-8")
    plan = realrepos.install_plan(tmp_path, ["src/fleet/fleet_tools.py", "docs.md"])
    assert plan[0] == ["--editable", ".[dev,fleet]"]


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib is new in Python 3.11")
def test_a_project_kept_in_a_subfolder_and_pixi_test_tools_are_installed(realrepos, tmp_path):
    # Found on real repositories: the code lived in claude-tooling/ with its own requirements, and pytest-cov
    # came from a pixi feature, so pytest refused --cov.
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "p"\n[tool.pixi.feature.tests.pypi-dependencies]\npytest-cov = "*"\n'
        'p = { path = ".", editable = true }\n', encoding="utf-8")
    (tmp_path / "claude-tooling").mkdir()
    (tmp_path / "claude-tooling" / "requirements.txt").write_text("fastapi\n", encoding="utf-8")
    plan = realrepos.install_plan(tmp_path, ["claude-tooling/app/api/routes/chat.py"])
    assert plan == [["--editable", "."], ["pytest-cov"], ["--requirement", "claude-tooling/requirements.txt"],
                    ["pytest"]]


def test_a_setup_py_project_asks_for_the_usual_test_extras(realrepos, tmp_path):
    (tmp_path / "setup.py").write_text("", encoding="utf-8")
    assert realrepos.install_plan(tmp_path) == [["--editable", ".[test,tests,testing]"], ["pytest"]]


def test_the_summary_reads_what_the_checks_hand_back_as_data(realrepos):
    proven = {"id": "a", "repo": "o/r", "commit": "1" * 40, "tool": "claude", "outcome": "proven", "seconds": 61.0,
              "setup": [{"run": "pip install --editable .", "ok": True}],
              "result": {"verdict": "proven", "notes": ["<img src=x onerror=alert(1)> | @someone"],
                         "stats": {"functions": 2, "inputs": 300, "mutants": 10, "killed": 8},
                         "findings": [{"kind": "changed", "function": "m.f", "input": "f(1)", "suspect": {"line": 3}}]}}
    broken = {"id": "b", "repo": "o/s", "outcome": "setup failed",
              "setup": [{"run": "git clone", "ok": False, "tail": "fatal: not found"}]}
    garbled = {"id": 5, "result": {"findings": "not a list", "stats": [], "notes": [1, 2]}, "seconds": "soon"}
    rows = [realrepos.row(r) for r in (proven, broken, garbled)]
    text = realrepos.summary(rows)
    assert "3 repositories: 1 no result, 1 proven, 1 setup failed. Findings: 1 changed." in text
    assert "<img" not in text and "&lt;img" in text and "\\|" in text and "@someone" not in text
    assert rows[0]["findings"] == [{"kind": "changed", "function": "m.f", "input": "f(1)", "expected": "",
                                    "actual": "", "line": "3"}]
    assert rows[0]["stats"] == {"functions": 2, "inputs": 300, "mutants": 10, "killed": 8}
    assert rows[1]["detail"] == "fatal: not found" and rows[1]["installs_failed"] == ["git clone"]
    assert rows[2]["seconds"] is None and rows[2]["findings"] == []


def test_a_row_says_why_a_check_stopped_before_any_note(realrepos):
    # 22 December: in run 50951552662 a stopped check (resilient-tech/india-compliance) showed a note, "83
    # functions changed", instead of why it stopped; a note of the names hidden from it is never the one shown
    stopped = {"id": "a", "outcome": "stopped", "result": {"verdict": "stopped", "stopped": "could not import x.ts",
                                                          "notes": ["83 functions changed"]}}
    held = {"id": "b", "outcome": "held", "result": {"verdict": "held", "notes": [
        "hid 1 secret-looking environment variable", "skipped kor.go:run: methods are not supported yet"]}}
    assert [realrepos.row(r)["detail"] for r in (stopped, held)] == [
        "could not import x.ts", "skipped kor.go:run: methods are not supported yet"]


def test_the_gallery_shows_each_test_and_nothing_can_break_out_of_its_code(realrepos):
    source = 'def test_f():\n    assert f("```") == 1\n'
    found = {"repo": "o/r", "commit": "1" * 40, "tool": "claude", "title": "Fix `f`", "seconds": 9.5,
             "result": {"findings": [{"title": "Your tests miss a bug", "function": "m.f`x", "input": "f('a')",
                                      "expected": "1", "actual": "2", "checked": "fails twice",
                                      "test": {"command": "python -m pytest t.py", "source": source}}]}}
    forged = {"repo": "o/r](https://evil.example)", "commit": "1" * 40, "result": found["result"]}
    text = realrepos.gallery([found, forged, {"result": "not a table"}])
    assert [line for line in text.splitlines() if line.startswith("## ")] == ["## o/r"] and "evil" not in text
    assert "[111111111](https://github.com/o/r/commit/" + "1" * 40 + ")" in text
    assert "````python\n" + source + "````" in text  # a fence longer than the backticks inside
    assert "`m.f'x`" in text and "- Expected `1`; got `2`" in text and "- Run: `python -m pytest t.py`" in text
    gap = dict(found, result={"findings": [{"kind": "untested", "title": "No test covers this change", "function": "m.g",
                                            "input": "g(0)", "expected": "returned 0", "actual": "returned 1"}]})
    assert "- Your code: `returned 0`; with the planted bug `returned 1`" in realrepos.gallery([gap])
    # A test for a new test that can't fail pins the new behaviour, so its expected value is your code's. Run
    # 51104790500 (tabato/viral-ops) showed the two values under each other's names.
    pinned = dict(found, result={"findings": [{"kind": "cant-fail", "title": "Your new test can't fail",
                                               "function": "m.h", "input": "h(529)", "expected": "returned 'retry'",
                                               "actual": "returned 'error'"}]})
    assert "- Now: `returned 'retry'`; before `returned 'error'`" in realrepos.gallery([pinned])
    assert realrepos.gallery([]) == "No findings.\n"


def _found(repo, commit, **finding):
    return {"repo": repo, "commit": commit, "tool": "claude", "title": "Fix f", "seconds": 9.5,
            "result": {"findings": [dict({"kind": "changed", "title": "Behaviour changed", "function": "m.f",
                                          "input": "f(1)", "expected": "1", "actual": "2", "checked": "twice",
                                          "test": {"command": "python -m pytest t.py", "source": "x = 1\n"}},
                                         **finding)]}}


def test_the_runs_page_lists_every_finding_in_a_section_no_record_can_break_out_of(realrepos, tmp_path):
    cases = tmp_path / "real-repos.json"
    known = [{"id": f"o--r{i}", "repo": f"o/r{i}", "commit": str(i) * 40, "python": "3.13", "batch": 1}
             for i in range(1, 6)]
    cases.write_text(json.dumps({"repos": known}), encoding="utf-8")
    forged = dict(_found("o/r1", "1" * 40, title="</details>[click](https://evil.example) @team",
                         checked="<script>x</script> www.evil.example"),
                  tool="<b>@someone</b>", seconds="</details><img src=x>")
    quiet = {"repo": "o/r2", "commit": "2" * 40, "result": {"findings": []}}
    stranger = _found("www.evil.example/x", "3" * 40)  # a repository real-repos.json doesn't hold
    text = realrepos.findings_section([forged, quiet, stranger], path=cases)
    assert text.count("<details>") == 1 and text.count("</details>") == 1 and text.rstrip().endswith("</details>")
    assert not any(bad in text for bad in ("<b>", "<img", "<script>", "@someone", "@team", "](https://evil",
                                           "https://evil", "www.evil", "in </"))
    assert [line for line in text.splitlines() if line.startswith("## ")] == ["## o/r1"]
    assert realrepos.findings_section([quiet, stranger], path=cases) == ""

    big = [_found(f"o/r{i}", str(i) * 40, test={"command": "pytest", "source": "x = 1\n" * 2000}) for i in (3, 4, 5)]
    one = len(realrepos.gallery([big[0]]).encode("utf-8"))
    text = realrepos.findings_section(big, limit=2 * one + 10, path=cases)
    assert [line for line in text.splitlines() if line.startswith("## ")] == ["## o/r3", "## o/r4"]
    assert "Left out, to keep this page under GitHub's limit: o/r5. Their findings are in their result-* artifacts." \
        in text


def test_the_summary_command_adds_every_finding_when_asked(realrepos, tmp_path, capsys):
    entry = realrepos.load()[0]
    (tmp_path / "a.json").write_text(json.dumps(_found(entry["repo"], entry["commit"])), encoding="utf-8")
    realrepos.main(["summary", str(tmp_path)])
    assert "<details>" not in capsys.readouterr().out
    realrepos.main(["summary", str(tmp_path), "--findings"])
    out = capsys.readouterr().out
    assert out.index("| repository |") < out.index("<details>") < out.index(f"## {entry['repo']}")


def test_a_table_cell_holds_no_link_a_stranger_wrote(realrepos):
    cell = realrepos._cell("see [here](https://evil.example) or www.evil.example, @x <i>")
    assert "\\[here\\]" in cell and "://" not in cell and "www." not in cell and "@x" not in cell and "<i>" not in cell
    assert cell.replace("\u200b", "").replace("\\", "") == "see [here](https://evil.example) or " \
        "www.evil.example, @x &lt;i&gt;"


@pytest.fixture
def pickrepos(realrepos):
    import pickrepos
    return pickrepos


def _repo(name, stars=50, **extra):
    return dict({"nameWithOwner": name, "stargazerCount": stars, "diskUsage": 2048, "isArchived": False,
                 "isFork": False, "isPrivate": False, "primaryLanguage": {"name": "TypeScript"}}, **extra)


def test_the_picker_keeps_by_fixed_rules_and_says_why_it_left_each_out(pickrepos):
    rules = pickrepos.left_out_by_metadata
    assert rules(_repo("o/a"), "javascript") is None
    assert rules(_repo("o/a", stars=9), "javascript") == "9 stars"
    assert rules(_repo("o/a", diskUsage=40 * 1024), "javascript") == "40 MB"
    assert rules(_repo("o/a", isFork=True), "javascript") == "private, archived or a fork"
    assert rules(_repo("o/a"), "go") == "mostly TypeScript"
    assert pickrepos.heavy(["react", "@playwright/test", "electron", "expo-router", "@tensorflow/tfjs"],
                           "javascript") == ["@playwright/test", "@tensorflow/tfjs", "electron"]
    assert pickrepos.heavy(["github.com/go-rod/rod", "github.com/spf13/cobra"], "go") == ["github.com/go-rod/rod"]
    pulls = [{"repository": _repo("o/small", 20), "mergeCommit": {"oid": "a" * 40}, "mergedAt": "2026-12-01", "n": 1},
             {"repository": _repo("o/big", 900), "mergeCommit": {"oid": "b" * 40}, "mergedAt": "2026-11-01", "n": 2},
             {"repository": _repo("o/big", 900), "mergeCommit": {"oid": "c" * 40}, "mergedAt": "2026-12-09", "n": 3},
             {"repository": _repo("o/open", 999), "mergeCommit": None, "n": 4},  # no merge commit: nothing to check
             {"repository": _repo("o/Known", 5000), "mergeCommit": {"oid": "d" * 40}, "n": 5}]
    grouped = pickrepos.by_repository(pulls, exclude={"o/known"})
    assert [(repo["nameWithOwner"], [p["n"] for p in prs]) for repo, prs in grouped] == [("o/big", [3, 2]),
                                                                                       ("o/small", [1])]


def test_the_picks_report_escapes_what_strangers_wrote(pickrepos):
    picks = [{"id": "o--r", "repo": "o/r", "title": "Fix ```` and | <b>"}]
    text = pickrepos.report(picks, [("o/x](https://evil.example)", 12, "no test files <script>")], "javascript")
    assert "`````json\n" in text  # a fence longer than any run of backticks in the picks
    assert "<script>" not in text and "&lt;script&gt;" in text
    assert pickrepos._go_text(["func f() int {", "\t// a comment", "\treturn 1 // one", "}"], 1, 4) == \
        "func f() int { return 1 }"


@pytest.mark.skipif(shutil.which("node") is None or not (ROOT / "benchmarks" / "node_modules" / "typescript").exists(),
                    reason="needs Node and npm's typescript package in benchmarks/ (pick-repos.yml installs it)")
def test_the_javascript_reader_lists_what_a_file_exports_without_comments(pickrepos, tmp_path):
    source = tmp_path / "price.ts"
    source.write_text(
        "// a comment\nexport function total(items: number[]): number {\n  // why\n  return items.length;\n}\n"
        "function hidden() { return 1 }\nexport const half = (n: number) => n / 2;\n"
        "export class Cart {\n  constructor(private n: number) {}\n  add(x: number) { return this.n + x; }\n"
        "  get size() { return this.n; }\n}\nconst later = () => 3;\nexport { later };\n", encoding="utf-8")
    common = tmp_path / "old.cjs"
    common.write_text("function a() { return 1 }\nexports.b = function () { return 2 };\nmodule.exports = { a };\n",
                      encoding="utf-8")
    reader = pickrepos.Reader("javascript", tmp_path / "work")
    found = reader.functions({"price.ts": source.read_text(encoding="utf-8"), "old.cjs": common.read_text(encoding="utf-8")})
    assert sorted(found["price.ts"]) == ["Cart.add", "Cart.constructor", "Cart.size", "half", "later", "total"]
    assert "why" not in found["price.ts"]["total"] and "comment" not in found["price.ts"]["total"]
    assert sorted(found["old.cjs"]) == ["a", "b"]


@pytest.mark.skipif(shutil.which("go") is None, reason="needs Go on PATH")
def test_the_go_reader_lists_functions_that_are_not_methods(pickrepos, tmp_path):
    text = ("package p\n\n// Total adds.\nfunc Total(a, b int) int {\n\t// sum\n\treturn a + b\n}\n\n"
            "func (c *Cart) Add(x int) int { return x }\n\nfunc init() {}\n")
    found = pickrepos.Reader("go", tmp_path / "work").functions({"p.go": text})
    assert found == {"p.go": {"Total": "func Total(a, b int) int { return a + b }"}}
