"""Security rules for llmproof's own code, checked on every test run.

llmproof runs code by design, so automated scanners will read it closely. These
tests fail on the patterns such scanners report, before a release can carry one.
Where llmproof runs code on purpose (your functions, your tests, the tests it
writes), SECURITY.md says so, and the rules below pin down how.
"""

from __future__ import annotations

import ast
import fnmatch
import json
import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "llmproof"
OWN_CODE = sorted(PACKAGE.rglob("*.py"))
# Everything the source archive ships, which is what scanners of PyPI releases read, plus the
# benchmark tools that live next to it.
SHIPPED = (OWN_CODE + sorted(PACKAGE.rglob("*.mjs")) + sorted(PACKAGE.rglob("*.go"))
           + sorted((ROOT / "tests").rglob("*.py"))
           + sorted((ROOT / "benchmarks").rglob("*.py")))

BANNED_BUILTINS = {"exec", "eval", "compile", "__import__", "execfile"}
BANNED_ATTRIBUTES = {
    ("os", "system"), ("os", "popen"), ("os", "startfile"), ("subprocess", "getoutput"), ("subprocess", "getstatusoutput"),
    ("os", "execl"), ("os", "execlp"), ("os", "execv"), ("os", "execvp"), ("os", "spawnl"), ("os", "spawnv"),
    ("pickle", "load"), ("pickle", "loads"), ("marshal", "load"), ("marshal", "loads"), ("shelve", "open"),
    ("yaml", "load"), ("yaml", "load_all"), ("yaml", "unsafe_load"), ("yaml", "full_load"),
    ("tempfile", "mktemp"), ("ssl", "_create_unverified_context"),
    ("importlib", "import_module"), ("runpy", "run_path"), ("runpy", "run_module"),
}
# The one place that imports code by name on purpose: the harness imports the module whose
# functions you changed, in its own process, the way pytest imports your tests (see SECURITY.md).
DYNAMIC_IMPORT_ALLOWED = {"_harness.py"}
PROCESS_STARTERS = {"run", "Popen", "call", "check_call", "check_output"}


def _calls(path: pathlib.Path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            yield node


def _where(path: pathlib.Path, node: ast.AST) -> str:
    return f"{path.relative_to(PACKAGE).as_posix()}:{node.lineno}"


def test_no_dynamic_code_execution():
    hits = []
    for path in OWN_CODE:
        rel = path.relative_to(PACKAGE).as_posix()
        for call in _calls(path):
            func = call.func
            if isinstance(func, ast.Name) and func.id in BANNED_BUILTINS:
                hits.append(f"{_where(path, call)} {func.id}")
            elif isinstance(func, ast.Attribute):
                base = ast.unparse(func.value).split(".")[-1]
                if (base, func.attr) in BANNED_ATTRIBUTES and not (func.attr == "import_module" and rel in DYNAMIC_IMPORT_ALLOWED):
                    hits.append(f"{_where(path, call)} {base}.{func.attr}")
                if func.attr in ("exec_module", "spec_from_file_location"):
                    hits.append(f"{_where(path, call)} {func.attr}")
    assert hits == []


def test_no_shell_and_no_unverified_connections():
    hits = []
    for path in OWN_CODE:
        for call in _calls(path):
            for kw in call.keywords:
                if kw.arg == "shell" and not (isinstance(kw.value, ast.Constant) and kw.value.value is False):
                    hits.append(f"{_where(path, call)} shell={ast.unparse(kw.value)}")
                if kw.arg == "verify" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
                    hits.append(f"{_where(path, call)} verify=False")
            func = call.func
            if isinstance(func, ast.Attribute) and func.attr in ("md5", "sha1") and not any(k.arg == "usedforsecurity" for k in call.keywords):
                hits.append(f"{_where(path, call)} {func.attr} without usedforsecurity=False")
    assert hits == []


def test_processes_start_from_argument_lists():
    # A command written as one string is how shell injection starts; every process gets a list.
    hits = []
    for path in OWN_CODE:
        for call in _calls(path):
            func = call.func
            if isinstance(func, ast.Attribute) and func.attr in PROCESS_STARTERS and ast.unparse(func.value) == "subprocess":
                first = call.args[0] if call.args else None
                if isinstance(first, (ast.Constant, ast.JoinedStr, ast.BinOp)):
                    hits.append(f"{_where(path, call)} subprocess.{func.attr} with a string command")
    assert hits == []


@pytest.mark.skipif(sys.version_info < (3, 10), reason="sys.stdlib_module_names is new in Python 3.10")
def test_harness_and_plugin_use_only_the_standard_library():
    # They run inside your project's environment, which llmproof must not depend on.
    allowed = set(sys.stdlib_module_names) | {"__future__", "pytest", "llmproof_harness", "llmproof_files", "llmproof_programs", "llmproof_shapes"}
    for name in ("_harness.py", "_files.py", "_programs.py", "_shapes.py", "_plugin.py", "_pytest_main.py"):
        tree = ast.parse((PACKAGE / name).read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imported.add(node.module.split(".")[0])
        assert imported <= allowed, (name, imported - allowed)


def test_the_go_reader_uses_only_gos_own_packages_and_starts_nothing():
    # It reads the Go files a change touched; it must not run them, start programs, or reach the network.
    source = (PACKAGE / "_goparse.go").read_text(encoding="utf-8")
    block = source.split("import (", 1)[1].split(")", 1)[0]
    imported = set(re.findall(r'^\s*"([^"]+)"\s*$', block, re.M))
    assert imported and all("." not in name.split("/")[0] for name in imported)  # the standard library only
    assert not imported & {"os/exec", "syscall", "unsafe", "plugin", "net", "net/http", "reflect"}, imported


def test_the_javascript_harness_uses_only_nodes_own_modules_and_never_runs_text_as_code():
    # It runs inside your project's Node, so it may depend on nothing else; it builds values from
    # JSON recipes, so nothing in it turns a string into code.
    text = (PACKAGE / "_jsharness.mjs").read_text(encoding="utf-8")
    imports = re.findall(r"^import .+ from '([^']+)';$", text, re.M)
    assert imports and all(name.startswith("node:") or name == "./llmproof-guard.mjs" for name in imports), imports
    assert not re.search(r"\beval\s*\(|new Function\b|\bvm\.|child_process|\bexecSync\b|\bspawn\b", text)


def test_the_javascript_guard_uses_only_nodes_own_modules_and_starts_no_program():
    # It stands in for what starts programs, reaches other machines and writes files, in the harness and in the findings' tests.
    # Of Node's functions that start one, it calls none but to have Node say what is wrong with what it was given.
    text = (PACKAGE / "_jsguard.mjs").read_text(encoding="utf-8")
    imports = re.findall(r"^import .+ from '([^']+)';$", text, re.M)
    assert imports and all(name.startswith("node:") for name in imports), imports
    assert not re.search(r"\beval\s*\(|new Function\b|\bvm\.|\bimport\s*\(", text)
    starts = re.findall(r"childProcess(?:\.|\[)\w+[^\n]*|before[.\[]\w+[^\n]*", text)
    assert [line for line in starts if not line.startswith("childProcess.ChildProcess")] == [
        "before[name](program, ...args) };", "before.exec, childProcess, args);", "before.execSync(command, options)),",
        "before.fork(program, ...args);", "childProcess[name] = likeIt(function_, before[name]);",
        "before[name][promisify.custom]) continue;"], starts


def test_the_javascript_resolver_uses_only_nodes_own_modules_and_loads_nothing_but_your_projects_compiler():
    # It loads before your code, in the harness and in the findings' tests, and makes a stand-in's source from the names
    # a declaration file exports: it may depend on nothing else, and nothing in it turns text into code or imports any.
    # The one thing it loads is a compiler that your project has installed, by the folder it is in (WITH).
    shipped = ["_jsguard.mjs", "_jsharness.mjs", "_jsresolve.mjs"]
    assert sorted(p.name for p in PACKAGE.glob("*.mjs")) == shipped  # each checked here
    text = (PACKAGE / "_jsresolve.mjs").read_text(encoding="utf-8")
    imports = re.findall(r"^import .+ from '([^']+)';$", text, re.M)
    assert imports and all(name.startswith("node:") for name in imports), imports
    assert not re.search(r"\beval\s*\(|new Function\b|\bvm\.|child_process|\bexecSync\b|\bspawn\b|\bimport\s*\(", text)
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//"))
    assert re.findall(r"\brequire\([^)]*\)|\brequire\w+\([^)]*\)", code) == ["require(folder)", "require(babel)"]


def test_the_packages_the_javascript_tests_use_are_pinned_and_come_from_npm_alone():
    # CI installs them with npm ci, which takes what the lock file says and checks each against its hash. No script of theirs runs.
    folder = ROOT / "tests" / "js"
    wanted = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((folder / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    assert wanted["private"] and lock.pop("")["dependencies"] == wanted["dependencies"]
    assert all(v[:1].isdigit() for v in wanted["dependencies"].values()), wanted["dependencies"]
    assert all(lock[f"node_modules/{name}"]["version"] == v for name, v in wanted["dependencies"].items())
    for name, entry in lock.items():
        assert entry["resolved"].startswith("https://registry.npmjs.org/") and entry["integrity"].startswith("sha512-"), name
        assert "hasInstallScript" not in entry, name


def test_no_bind_all_interfaces_literal():
    hits = [
        _where(path, node)
        for path in OWN_CODE
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant) and node.value == "0.0.0.0"
    ]
    assert hits == []


def test_no_exec_or_eval_text_in_anything_shipped():
    # Some scanners match text, not syntax: a call written inside a string or a help message
    # counts. This covers the tests too, since the source archive ships them, and the import builtin
    # called by name, which a test once used to skip itself (compile is left to the AST rule above, as
    # re.compile is everywhere).
    pattern = re.compile(r"\b(?:exec|eval)\s*\(|__import__\s*\(")
    hits = [
        f"{path.relative_to(ROOT).as_posix()}:{n}"
        for path in SHIPPED
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if pattern.search(line)
    ]
    assert hits == []


def test_no_code_is_passed_to_an_interpreter_as_text():
    # Code llmproof runs is written to a file and the file is run: `python -c CODE` hands the interpreter text, even
    # when the text is a constant. git's -c (a setting) is not that: its argument list starts with the word "git".
    # The text rule finds the same in scripts a test writes out and runs.
    hits = []
    pattern = re.compile(r"""["']-c["'],\s*f?["'](?:import|from|print)\b""")
    for path in (p for p in SHIPPED if p.suffix == ".py"):
        text = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(text, filename=str(path))):
            if isinstance(node, (ast.List, ast.Tuple)) and len(node.elts) > 1:
                first, second = node.elts[:2]
                if isinstance(second, ast.Constant) and second.value == "-c" and not isinstance(first, ast.Constant):
                    hits.append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno}")
        hits += [f"{path.relative_to(ROOT).as_posix()}:{n}" for n, line in enumerate(text.splitlines(), 1)
                 if pattern.search(line)]
    assert sorted(set(hits)) == []


def test_no_workflow_or_action_passes_code_to_an_interpreter_as_text():
    # The same rule for the scripts the workflows and actions run: release.yml read the version with
    # python -c "import ...", and a scanner reading the repository can't tell a constant from code built from input.
    files = _workflow_files() + [p for p in (ROOT / "action.yml", ROOT / "comment" / "action.yml") if p.exists()]
    if not files:
        pytest.skip("the source archive has no workflows")
    interpreter = re.compile(r"\b(?:python3?|py|node)(?:\.exe)?(?: +-[A-Za-z]+)* +(?:-c|-e|-p|--eval|--print)\b")
    hits = [f"{path.name}: {line.strip()}" for path in files for script in _scripts(path.read_text(encoding="utf-8"))
            for line in script.splitlines() if interpreter.search(line)]
    assert hits == []


def test_no_hidden_bidirectional_text():
    # "Trojan Source": direction overrides make code read differently from how it runs.
    bidi = {chr(c) for c in [*range(0x202A, 0x202F), *range(0x2066, 0x206A)]}
    hits = [
        f"{path.relative_to(ROOT).as_posix()}:{n}"
        for path in SHIPPED
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if bidi & set(line)
    ]
    assert hits == []


def _top_names(node: ast.stmt) -> list[str]:
    if isinstance(node, ast.Assign):
        return [t.id for t in node.targets if isinstance(t, ast.Name)]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return [node.target.id]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    return []


def test_no_module_gives_a_top_level_name_twice():
    # A second SHAPES in test_end_to_end.py replaced the first, so the test that used the first checked code that
    # never changed (it failed on CI, on every system, and nowhere said why). Ruff finds a function given twice;
    # not a value.
    twice = []
    for path in (p for p in SHIPPED if p.suffix == ".py"):
        seen: dict[str, int] = {}
        for node in ast.parse(path.read_text(encoding="utf-8"), filename=str(path)).body:
            for name in _top_names(node):
                if name in seen:
                    twice.append(f"{path.relative_to(ROOT).as_posix()}: {name}, at lines {seen[name]} and {node.lineno}")
                seen.setdefault(name, node.lineno)
    assert twice == []


def test_releases_wait_for_the_security_scan():
    workflows = ROOT / ".github" / "workflows"
    if not workflows.is_dir():
        pytest.skip("the source archive has no workflows")
    release = (workflows / "release.yml").read_text(encoding="utf-8")
    assert "uses: ./.github/workflows/security.yml" in release
    assert re.search(r"publish:\s*\n\s*needs: \[[^\]]*\bsecurity\b", release)


def test_release_files_are_attested_and_carry_a_bill_of_materials():
    workflows = ROOT / ".github" / "workflows"
    if not workflows.is_dir():
        pytest.skip("the source archive has no workflows")
    release = (workflows / "release.yml").read_text(encoding="utf-8")
    assert re.search(r"publish:\s*\n\s*needs: \[[^\]]*\battest\b", release)  # nothing reaches PyPI unattested
    assert "uses: actions/attest-build-provenance@" in release and "uses: actions/attest-sbom@" in release
    assert "attestations: true" in release  # PEP 740, on PyPI
    assert re.search(r'"cyclonedx-bom==\d+\.\d+\.\d+"', release)  # the SBOM tool, at one exact version
    # actions/attest takes a CycloneDX file only with its bomFormat, specVersion and serialNumber, and
    # --output-reproducible leaves the serial number out (it is random): v0.1.0rc2's run stopped there, before PyPI.
    # The release files themselves are still built reproducibly (security.yml builds them twice).
    assert "--output-reproducible" not in release


def test_the_pypi_check_waits_out_the_ten_minutes_pypi_caches_its_index_for():
    # PyPI's index pages are cached for up to 600 s (`Cache-Control: max-age=600`), and a CDN edge can keep the copy
    # from before an upload that long. pypi-check #2 (run 51127247343), 3 minutes after 0.2.0's upload, installed it
    # on Linux, while Windows and macOS were told the newest was 0.2.0rc2 in all five tries, 30 s apart.
    workflows = ROOT / ".github" / "workflows"
    if not workflows.is_dir():
        pytest.skip("the source archive has no workflows")
    check = (workflows / "pypi-check.yml").read_text(encoding="utf-8")
    attempts = re.search(r"for attempt in ([\d ]+); do", check).group(1).split()
    assert attempts == [str(n) for n in range(1, len(attempts) + 1)], attempts
    assert f'[ "$attempt" = {len(attempts)} ] && exit 1' in check  # the last try ends the job
    pause = int(re.search(r"^ +sleep (\d+)$", check, re.M).group(1))
    waited = (len(attempts) - 1) * pause
    assert waited >= 600, (len(attempts), pause)
    # and the job's own time limit leaves five minutes for the install, the demo and the MCP server
    assert waited + 5 * 60 <= int(re.search(r"timeout-minutes: (\d+)", check).group(1)) * 60, waited


def _workflow_files():
    return sorted((ROOT / ".github" / "workflows").glob("*.yml")) + sorted((ROOT / "examples").rglob("*.yml"))


def test_ci_never_runs_untrusted_code_with_secrets():
    # pull_request_target runs a fork's code with the base repository's secrets and a write token.
    files = _workflow_files()
    if not files:
        pytest.skip("the source archive has no workflows")
    for path in files:
        assert "pull_request_target" not in path.read_text(encoding="utf-8"), path.name


def test_the_comment_workflow_never_touches_the_pull_requests_code():
    # It holds a token that can write comments, so it must not check out or run what the PR brings.
    path = ROOT / "examples" / "workflows" / "llmproof-comment.yml"
    if not path.exists():
        pytest.skip("the source archive has no examples")
    text = path.read_text(encoding="utf-8")
    assert "actions/checkout" not in text and "head_sha" not in text and "pip install -e" not in text


def test_the_job_that_runs_pull_request_code_has_a_read_only_token():
    path = ROOT / "examples" / "workflows" / "llmproof.yml"
    if not path.exists():
        pytest.skip("the source archive has no examples")
    text = path.read_text(encoding="utf-8")
    assert re.search(r"^permissions:\n  contents: read\n", text, re.M) and "write" not in text
    assert "persist-credentials: false" in text


def _jobs(text: str) -> dict:
    """A workflow's jobs, by name, as text: enough for rules about what each job may do."""
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z][a-z0-9_-]*):\n", body, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def _scripts(text: str) -> list:
    """Every run: script in a workflow or action, one-line or block."""
    scripts, lines = [], text.splitlines()
    for i, line in enumerate(lines):
        match = re.match(r"^(\s*)(?:- )?run: (.*)$", line)
        if not match:
            continue
        if match.group(2).strip() not in ("|", ">"):
            scripts.append(match.group(2))
            continue
        indent, block = len(match.group(1)), []
        for later in lines[i + 1:]:
            if later.strip() and len(later) - len(later.lstrip()) <= indent:
                break
            block.append(later)
        scripts.append("\n".join(block))
    return scripts


@pytest.mark.parametrize("workflow, strangers, summary", [
    ("real-repos.yml", ("realrepos.py setup", "realrepos.py check"), "realrepos.py summary"),  # their setup and tests
    ("swebench.yml", ("swebench.py check",), "swebench.py summary"),  # patched projects and their tests
])
def test_the_runs_of_strangers_code_get_no_token_and_no_secrets(workflow, strangers, summary):
    path = ROOT / ".github" / "workflows" / workflow
    if not path.exists():
        pytest.skip("the source archive has no workflows")
    text = path.read_text(encoding="utf-8")
    assert re.search(r"^on:\n  workflow_dispatch:\n", text, re.M) and "\n  push:" not in text  # started by hand
    assert re.search(r"^permissions: \{\}$", text, re.M)
    assert "secrets." not in text and "github.token" not in text and "id-token" not in text
    jobs = _jobs(text)
    for name, job in jobs.items():
        runs_strangers_code = any(command in job for command in strangers)
        if runs_strangers_code or summary in job:
            assert "    permissions: {}" in job, name
        if "actions/checkout" in job:
            assert "persist-credentials: false" in job and not runs_strangers_code, name
        if re.search(r"download-artifact@.*\n\s+with:\n\s+name: bundle\n", job):  # checked before anything from it is used
            assert job.index("sha256sum --check --strict") < job.index("bundle/"), name
            used = job[job.index("sha256sum --check --strict"):]
            assert "if: always()" not in used.split("upload-artifact")[0], name  # nor used when the check failed
        # Building a project from source runs that project's code: only llmproof's, or where the token can do nothing.
        if any(not command.rstrip().endswith(" .") for command in re.findall(r"pip wheel[^\n]*", job)):
            assert "    permissions: {}" in job and "actions/checkout" not in job, name
    assert "contents: read" in jobs["package"] and not any(command in jobs["package"] for command in strangers)


def test_no_workflow_uses_a_cache():
    # Strangers' code runs on this repository's machines (real-repos.yml). A cache it wrote could be
    # restored by a later workflow on the same branch, such as a release, so no workflow keeps one.
    # setup-go keeps one unless told not to, so each use of it says `cache: false`, the only value allowed.
    for path in _workflow_files():
        text = path.read_text(encoding="utf-8")
        assert "actions/cache" not in text, path.name
        assert all(v.strip() == "false" for v in re.findall(r"^\s+cache:([^#\n]*)", text, re.M)), path.name
        for step in re.split(r"\n\s+- ", text):
            assert "actions/setup-go@" not in step or re.search(r"^\s+cache: false\b", step, re.M), path.name


def test_third_party_actions_are_pinned_to_a_commit():
    # A tag can be moved to other code, as tj-actions/changed-files was in March 2025; a commit can't.
    for path in _workflow_files() + [ROOT / "action.yml", ROOT / "comment" / "action.yml"]:
        if not path.exists():
            continue
        for ref in re.findall(r"uses:\s*([^\s#`]+)", path.read_text(encoding="utf-8")):
            if ref.startswith(("./", "DeChuks-hub/llmproof")):
                continue  # this repository's own action and workflows
            assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", ref), (path.name, ref)


def test_workflows_pass_values_through_the_environment_never_into_scripts():
    for path in _workflow_files():
        assert all("${{" not in script for script in _scripts(path.read_text(encoding="utf-8"))), path.name


def test_actions_pass_inputs_through_the_environment_never_into_scripts():
    # ${{ inputs.x }} written inside run: is pasted into the script before bash reads it: script injection.
    for path in (ROOT / "action.yml", ROOT / "comment" / "action.yml"):
        if not path.exists():
            continue
        blocks = re.findall(r"run: \|\n((?:        .*\n?|\n)+)", path.read_text(encoding="utf-8"))
        assert blocks, path
        assert all("${{" not in block for block in blocks), path


def test_the_vscode_extension_starts_llmproof_without_a_shell_and_only_in_trusted_workspaces():
    # The extension runs llmproof, which runs the project's code: it must never be steered by a repository.
    folder = ROOT / "vscode"
    if not (folder / "src" / "extension.ts").exists():  # the source archive holds only its README
        pytest.skip("the source archive has no VS Code extension")
    sources = {p.name: p.read_text(encoding="utf-8") for p in sorted((folder / "src").rglob("*.ts"))}
    code = "\n".join(sources.values())
    assert "execFile(" in sources["extension.ts"]  # an argument list, never a command line
    for banned in (r"\bexec\s*\(", r"\beval\s*\(", r"new\s+Function\s*\(", r"shell\s*:\s*true", r"\bspawn\s*\(",
                   r"sendText\s*\(", r"child_process\"\)\.exec\b"):
        assert not re.search(banned, code), banned
    manifest = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    assert manifest["capabilities"]["untrustedWorkspaces"]["supported"] is False
    settings = manifest["contributes"]["configuration"]["properties"]
    # What runs, and with which options, comes only from your own settings: a repository's .vscode/settings.json
    # could otherwise pass --keep-env GITHUB_TOKEN, or --python a program of its own.
    assert settings["llmproof.path"]["scope"] == settings["llmproof.args"]["scope"] == "machine"
    assert not manifest.get("dependencies")  # nothing from npm ships in it, only VS Code's API and Node's own
    assert 'rel.startsWith(".llmproof/")' in sources["extension.ts"]  # the quick fix opens only llmproof's own tests
    assert "createWebview" not in code  # no web views: nothing for a content-security policy to guard yet
    # The tools that build it are pinned exactly (npm's lock file holds the hashes), and the package ships the
    # compiled extension, its manifest and its README, never its sources, tests or settings.
    assert all(v[:1].isdigit() for v in manifest["devDependencies"].values()), manifest["devDependencies"]
    lock = json.loads((folder / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    assert lock[""]["devDependencies"] == manifest["devDependencies"]
    assert all(lock[f"node_modules/{name}"]["version"] == v for name, v in manifest["devDependencies"].items())
    shipped = [line for line in (folder / ".vscodeignore").read_text(encoding="utf-8").splitlines()
               if line and not line.startswith("#")]
    assert shipped == ["**", "!package.json", "!README.md", "!out/extension.js", "!out/findings.js"]


def test_every_file_that_names_llmproofs_version_names_the_same_one():
    # A release would otherwise ship a wheel, an extension and a plugin that disagree about what they are.
    from llmproof import __version__

    version = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
    assert __version__ == version
    assert f"## {version} " in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    for manifest in (ROOT / "vscode" / "package.json", ROOT / "plugin" / ".claude-plugin" / "plugin.json"):
        if manifest.exists():  # the source archive ships neither
            assert json.loads(manifest.read_text(encoding="utf-8"))["version"] == _npm_spelling(version), manifest


def _npm_spelling(version: str) -> str:
    """A Python version as npm writes it: 0.1.0rc1 is 0.1.0-rc.1 (RELEASING.md's release candidate)."""
    match = re.fullmatch(r"(\d+\.\d+\.\d+)(?:(a|b|rc)(\d+))?", version)
    assert match, f"{version} is not a version RELEASING.md describes"
    release, kind, number = match.groups()
    return release if kind is None else f"{release}-{ {'a': 'alpha', 'b': 'beta', 'rc': 'rc'}[kind] }.{number}"


def test_a_release_candidates_version_has_one_spelling_for_python_and_one_for_npm():
    assert _npm_spelling("0.1.0") == "0.1.0"
    assert (_npm_spelling("0.1.0rc1"), _npm_spelling("1.2.3a2"), _npm_spelling("1.2.3b10")) == \
        ("0.1.0-rc.1", "1.2.3-alpha.2", "1.2.3-beta.10")
    with pytest.raises(AssertionError):
        _npm_spelling("0.1.0.dev1")  # a development version is never released


def _pushed_workflows():
    own = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
    return [p for p in own if re.search(r"^  push:", p.read_text(encoding="utf-8"), re.M)
            and "tags:" not in p.read_text(encoding="utf-8").split("\npermissions:")[0]]


def test_a_new_push_cancels_the_run_it_replaces():
    # Each push costs about 140 billed minutes (macOS counts ten times): a run a newer push made pointless
    # stops. release.yml (tags) never does, nor does security.yml when release.yml calls it.
    workflows = _pushed_workflows()
    if not workflows:
        pytest.skip("the source archive has no workflows")
    assert {p.name for p in workflows} >= {"ci.yml", "security.yml", "codeql.yml", "vscode.yml"}
    for path in workflows:
        block = re.search(r"^concurrency:[^\n]*\n((?:  .*\n)+)", path.read_text(encoding="utf-8"), re.M)
        assert block and "group: " in block.group(1) and "cancel-in-progress: " in block.group(1), path.name
    security = (ROOT / ".github" / "workflows" / "security.yml").read_text(encoding="utf-8")
    assert "cancel-in-progress: ${{ github.workflow == 'security' }}" in security  # not inside release.yml's call
    assert "concurrency:" not in (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")


def test_a_pull_requests_branch_is_tested_once_through_its_pull_request():
    # Dependabot's pull requests ran every workflow twice: for the push to their branch and for the pull request.
    # In November 2026 that was about 800 of the month's billed minutes. Pushes now run only on main.
    folder = ROOT / ".github" / "workflows"
    if not folder.exists():
        pytest.skip("the source archive has no workflows")
    for name in ("ci.yml", "security.yml", "vscode.yml", "codeql.yml"):
        trigger = re.split(r"\n(?:concurrency|permissions|jobs):", (folder / name).read_text(encoding="utf-8"))[0]
        assert "\n  pull_request:" in trigger, name
        push = re.search(r"^  push:\n((?:    .*\n)*)", trigger + "\n", re.M)
        assert push and re.search(r"^    branches: \[main\](?:  #.*)?$", push.group(1), re.M), name


def test_dependabot_opens_one_pull_request_a_month_per_ecosystem_and_never_rebases_it():
    # In November 2026 Dependabot's weekly pull requests, one per pip package and each rebased again and again,
    # spent the month's Actions minutes: every update and every rebase ran the whole test matrix. Now each
    # ecosystem gets one pull request a month for all its updates, brought up to date only by hand.
    path = ROOT / ".github" / "dependabot.yml"
    if not path.exists():
        pytest.skip("the source archive has no workflows")
    blocks = re.split(r"^  - (?=package-ecosystem:)", path.read_text(encoding="utf-8"), flags=re.M)[1:]
    assert {re.match(r"package-ecosystem: (\S+)", block).group(1) for block in blocks} >= {"github-actions", "pip"}
    for block in blocks:
        assert re.search(r"^    schedule:\n      interval: monthly$", block, re.M), block
        assert re.search(r"^    rebase-strategy: disabled$", block, re.M), block
        assert re.search(r'^    groups:\n      [\w-]+:\n        patterns: \["\*"\]$', block, re.M), block


def _matrix(workflow: str, job: str, event: str = "push") -> set:
    """The (system, Python) pairs a workflow's job runs for an event, expanded as GitHub does: every pair of the
    os and python-version lists, plus each include entry (a list, or a choice between two by the event)."""
    text = (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
    block = re.search(r"^      matrix:\n((?:        .*\n)+)", _jobs(text)[job], re.M)
    assert block and "exclude:" not in block.group(1), (workflow, job)  # not read here: list what runs instead
    lists = {key: [item.strip().strip('"') for item in items.split(",")]  # each in every part there is (test_parts.py)
             for key, items in re.findall(r"^        (os|python-version): \[(.*)\]", block.group(1), re.M)}
    pairs = {(system, python) for system in lists.get("os", []) for python in lists.get("python-version", [])}
    pairs |= set(re.findall(r'^          - os: (\S+).*\n            python-version: "([^"]+)"', block.group(1), re.M))
    choice = re.search(r"fromJSON\(github\.event_name == '(\w+)' && '(\[.*?\])' \|\| '(\[.*?\])'\)",
                       " ".join(block.group(1).split()))
    if choice:
        chosen = json.loads(choice.group(2) if event == choice.group(1) else choice.group(3))
        pairs |= {(entry["os"], entry["python-version"]) for entry in chosen}
    return pairs


LINUX = {("ubuntu-24.04", "3.9"), ("ubuntu-latest", "3.11"), ("ubuntu-latest", "3.13")}  # 26.04 has no 3.9


def test_pushes_test_on_linux_and_a_run_started_by_hand_on_every_system():
    # Until the repository is public, a Windows minute costs about 1.7 Linux minutes and a macOS minute about 10: in
    # November 2026 a push that changed code cost about 148 billed minutes, 124 of them for those two jobs. Pushes and pull
    # requests now test on Linux only; a run started by hand (Actions, ci, Run workflow) adds Windows and macOS,
    # for a release commit and for changes to code that runs on one system only.
    path = ROOT / ".github" / "workflows" / "ci.yml"
    if not path.exists():
        pytest.skip("the source archive has no workflows")
    text = path.read_text(encoding="utf-8")
    assert re.search(r"^  workflow_dispatch:", text.split("\nconcurrency:")[0], re.M)
    assert _matrix("ci.yml", "test", "push") == _matrix("ci.yml", "test", "pull_request") == LINUX
    assert _matrix("ci.yml", "test", "workflow_dispatch") == \
        LINUX | {("windows-latest", "3.13"), ("macos-latest", "3.13")}
    # A push never stops a run started by hand: each kind of run has a group of its own.
    assert "  group: ci-${{ github.event_name }}-${{ github.ref }}\n" in text


def test_the_first_minute_is_checked_with_the_built_wheel_alone_on_linux_and_windows():
    # L5: someone new installs the wheel in a fresh virtual environment and gets a verdict within 60 s, with no
    # configuration. A run started by hand (a release commit's) builds the wheel, installs it with no dependencies
    # (it needs none) and pytest beside it (which runs the proofs, as the README's first lines install it), and
    # times `llmproof demo`, which must prove its planted bug (exit code 1).
    path = ROOT / ".github" / "workflows" / "ci.yml"
    if not path.exists():
        pytest.skip("the source archive has no workflows")
    job = _jobs(path.read_text(encoding="utf-8"))["first-minute"]
    assert "if: github.event_name == 'workflow_dispatch'" in job
    assert re.search(r"^        os: \[ubuntu-latest, windows-latest\]$", job, re.M)
    assert "python -m build --wheel" in job and "-m venv fresh" in job and "--no-deps dist/*.whl" in job
    assert re.search(r'install --disable-pip-version-check "pytest==\d+\.\d+\.\d+"', job)
    assert "llmproof demo" in job and '"$code" -eq 1' in job and "-le 60" in job


def test_the_full_run_tests_every_python_on_every_system():
    # full.yml (G1, G2) is started by hand. While the repository was private, every Python on every system would have
    # cost most of a month's allowance (a Windows minute about 1.7 Linux minutes, a macOS minute about 10), so it ran
    # the oldest and the newest on Windows and the newest on macOS. The repository is public and its standard runners
    # are free: every supported Python on every system, and the suite five times in random order on Linux.
    path = ROOT / ".github" / "workflows" / "full.yml"
    if not path.exists():
        pytest.skip("the source archive has no workflows")
    linux = {("ubuntu-24.04", "3.9")} | {("ubuntu-latest", f"3.{minor}") for minor in range(10, 16)}
    elsewhere = {(system, f"3.{minor}") for system in ("windows-latest", "macos-latest") for minor in range(9, 16)}
    assert _matrix("full.yml", "matrix", "workflow_dispatch") == linux | elsewhere
    random_order = _jobs(path.read_text(encoding="utf-8"))["random-order"]
    assert "runs-on: ubuntu-latest" in random_order and "        seed: [1, 2, 3, 4, 5]\n" in random_order


def test_the_release_tests_where_setup_python_has_each_python_and_every_push_tests_the_source_archive():
    # The first release candidate (v0.1.0rc1, 14 December 2026) stopped before PyPI, on two things no run before it
    # had tried. release.yml asked for Python 3.9 on ubuntu-latest, Ubuntu 26.04 since November 2026, which
    # setup-python has none for: its Linux 3.9 job runs on Ubuntu 24.04, as ci.yml's and full.yml's do. And the
    # source archive's own tests, run as packagers run them (pytest alone beside it), stopped at a test that needed
    # coverage, a dev tool: security.yml's release-files job, which every push and every release runs, runs them too.
    folder = ROOT / ".github" / "workflows"
    if not folder.exists():
        pytest.skip("the source archive has no workflows")
    assert _matrix("release.yml", "test") == {("ubuntu-24.04", "3.9"), ("ubuntu-latest", "3.13"),
                                               ("windows-latest", "3.9"), ("windows-latest", "3.13")}
    job = _jobs((folder / "security.yml").read_text(encoding="utf-8"))["release-files"]
    assert "- name: Install the source archive and run its tests, as packagers do\n" in job
    assert 'sdist-venv/bin/python -m pip install --quiet dist-1/*.tar.gz "pytest>=7"' in job
    assert "cd sdist-check/llmproof-* && ../../sdist-venv/bin/python -m pytest -q -p no:cacheprovider" in job


def test_the_benchmarks_results_are_kept_90_days():
    # The October results lived only in the runs' artifacts, kept 14 days, so they expired before the README's
    # figures could be checked against them (C8). Results now stay for 90 days, the most a repository allows;
    # the bundles a run builds for its own jobs still go within days.
    folder = ROOT / ".github" / "workflows"
    if not folder.exists():
        pytest.skip("the source archive has no workflows")
    kept = {}
    for name in ("real-repos.yml", "swebench.yml", "mutmut.yml"):
        for step in re.findall(r"- uses: actions/upload-artifact@.*\n((?:        .*\n)+)", (folder / name).read_text(
                encoding="utf-8")):
            artifact = re.search(r"^          name: (\S+)", step, re.M).group(1)
            days = re.search(r"^          retention-days: (\d+)", step, re.M)
            kept[f"{name} {artifact}"] = int(days.group(1)) if days else None
    results = {key: days for key, days in kept.items() if key.split()[1].startswith(("result-", "summary", "mutmut-"))}
    assert len(results) == 5 and set(results.values()) == {90}, kept


def test_the_test_matrix_skips_pushes_of_documents_no_test_reads():
    path = ROOT / ".github" / "workflows" / "ci.yml"
    if not path.exists():
        pytest.skip("the source archive has no workflows")
    trigger = path.read_text(encoding="utf-8").split("\npermissions:")[0]
    for event in ("push", "pull_request"):
        rules = re.search(rf"^  {event}:\n    paths:.*\n((?:      - .*\n)+)", trigger, re.M)
        assert rules, event
        patterns = re.findall(r'- "([^"]+)"', rules.group(1))
        # the last pattern that matches a path decides, as GitHub reads them
        for doc, runs in (("HARDENING.md", False), ("docs/x.md", False), ("README.md", True), ("CHANGELOG.md", True),
                          ("plugin/skills/proof-gate/SKILL.md", True), ("tests/false_alarms/README.md", True),
                          ("src/llmproof/engine.py", True), ("benchmarks/bench.py", False),
                          ("benchmarks/README.md", True), ("benchmarks/speed-results.json", True),
                          ("benchmarks/results/swebench.json", True), ("benchmarks/swebench.py", True)):
            verdict = None
            for pattern in patterns:
                negated, glob = pattern.startswith("!"), pattern.lstrip("!")
                if fnmatch.fnmatchcase(doc, glob.replace("**", "*")):
                    verdict = not negated
            assert verdict is runs, (event, doc, patterns)


def test_the_published_metadata_holds_no_e_mail_address():
    # PyPI shows the author's address to everyone. Reports go through GitHub's private vulnerability reporting.
    address = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert not address.search(pyproject) and 'authors = [{ name = "Chukwu Nzubechi" }]' in pyproject
    for name in ("action.yml", "comment/action.yml", "vscode/package.json", "plugin/.claude-plugin/plugin.json",
                 ".claude-plugin/marketplace.json"):
        path = ROOT / name
        if path.exists():
            assert not address.search(path.read_text(encoding="utf-8")), name

