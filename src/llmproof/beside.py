"""Changed files none of your functions is in: data your code reads, templates, and what sets up your tests.

llmproof can call nothing of them, so a change to one alone was nothing to check. Beside a change to the code, one made
the test it broke look broken already: the old code, run where your files are, reads the new file too. Your tests run
for each file here that your Python uses, and a test that fails is proven in two copies of the old commit that differ by
the change alone (engine._Run._in_copies).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path, PurePosixPath

from . import gitdiff
from .targets import BESIDE, Target, functions_in, is_test_file, loose_code, module_name, same_code

_TESTS = re.compile(r"(^|/)(test_[^/]*|[^/]*_test)\.py$")
_PROSE = (".md", ".rst", ".txt")  # one names another in its links
# A project's own papers: a release script names them too, and only a test that reads one can fail on what it says
_PAPERS = re.compile(r"(readme|changelog|changes|history|news|contributing|contributors|authors|security|licen[sc]e|copying"
                     r"|notice|code_of_conduct)(\.\w+)?$", re.I)
_BUILDS = re.compile(r"(^|/)(setup|noxfile|conf)\.py$")  # run to package your project or its docs, never by your tests
_MOST = 100  # changed files looked for in your Python: of a bigger drop of data, the first by name
_DEEP = 3  # base.html, which layout.html extends, which index.html extends, which your Python names
# Where pytest reads your settings, at the top of your project: the file, and how the parts it reads start (None: all of it)
_SETTINGS = {"pytest.ini": None, ".pytest.ini": None, "tox.ini": "[pytest]", "setup.cfg": "[tool:pytest]",
             "pyproject.toml": "[tool.pytest"}


def targets(root: Path, touched: set[str], base_sha: str) -> list[Target]:
    """The changed files your tests could fail on though no function of yours is in them, as targets with no qualname, at
    the first line that changed: those your Python uses (used), pytest's settings, and a test file whose tests share
    something that changed, a fixture say."""
    uses = {rel: by for rel, by in used(root, touched).items() if not rel.endswith(".py") or _means_more(root, rel, base_sha)}
    uses.update({rel: "" for rel in touched if rel in _SETTINGS and _sets_pytest(root, rel, base_sha)
                 or holds_tests(rel) and _shares(root, rel, base_sha)})
    if not uses:
        return []
    diff = gitdiff.git(root, "diff", "--no-color", "--no-ext-diff", "--unified=0", "--no-renames", base_sha, "--", *sorted(uses))
    lines = {change.path: min(change.lines | change.deletions, default=1) or 1 for change in gitdiff.parse_diff(diff)}
    src = "src" if (root / "src").is_dir() and not (root / "src" / "__init__.py").exists() else ""
    return [Target(rel, rel, module_name(root, by)[1] if by and not is_test_file(by) else src, "", lines.get(rel, 1),
                   lines.get(rel, 1), reason=BESIDE, also=[by] if by else []) for rel, by in sorted(uses.items())]


def holds_tests(rel: str) -> bool:
    """Whether pytest looks for tests in this file: what its own share is read by them alone."""
    return bool(_TESTS.search(rel))


def used(root: Path, touched: set[str]) -> dict[str, str]:
    """{a changed file none of your functions is in: the Python file that uses it}, for those your Python uses: by its
    name; by its name, or its folder's, and its kind apart, as in fixture("users") or folder.glob("*.sql"); or through
    another of its kind, as a template extends one. A conftest.py, and any module your tests share, sets up tests
    without being named ("")."""
    changed = [rel for rel in sorted(touched) if not rel.endswith((*gitdiff.SOURCE_SUFFIXES, *gitdiff.UNRUNNABLE))
               or rel.endswith(".py") and not PurePosixPath(rel).stem.isidentifier()][:_MOST]  # run-job.py is a script
    found = _by_python(root, changed)
    asked = {rel: {rel} for rel in changed if rel not in found}  # each one left -> it, then what names it, and so on
    for _ in range(_DEEP):
        near = {name for names in asked.values() for name in names}
        named: dict[str, list[str]] = {}
        for kind in sorted({PurePosixPath(name).suffix for name in near} - {"", *_PROSE}):
            named.update(_written(root, {PurePosixPath(name).name for name in near if name.endswith(kind)}, f"*{kind}"))
        asked = {rel: {by for name in names for by in named.get(PurePosixPath(name).name, [])} - names - {rel}
                 for rel, names in asked.items()}
        known = _by_python(root, sorted({by for names in asked.values() for by in names})[:10 * _MOST])
        for rel, names in asked.items():
            if any(name in known for name in names):
                found[rel] = next(known[name] for name in sorted(names) if name in known)
        asked = {rel: names for rel, names in asked.items() if names and rel not in found}
    return {**found, **{rel: "" for rel in touched if rel.endswith(".py") and is_test_file(rel) and not holds_tests(rel)}}


def _by_python(root: Path, rels: list[str]) -> dict[str, str]:
    """{one of these files: the Python file that uses it}, by its name, or by its name or its folder's and its kind
    apart."""
    named = _written(root, {PurePosixPath(rel).name for rel in rels}, "*.py")
    found = {rel: by for rel in rels if (by := _first(named.get(PurePosixPath(rel).name, []), rel))}
    left = [rel for rel in rels if rel not in found and PurePosixPath(rel).suffix]
    kinds = _written(root, {PurePosixPath(rel).suffix for rel in left}, "*.py", apart=True)
    parts = {rel: [part for part in (PurePosixPath(rel).stem, PurePosixPath(rel).parent.name) if part]
             for rel in left if PurePosixPath(rel).suffix in kinds}
    named = _written(root, {part for each in parts.values() for part in each}, "*.py", quoted=True)
    for rel, each in parts.items():
        by = _first([name for part in each for name in named.get(part, [])], rel)
        if by:
            found[rel] = by
    return found


def _first(by: list[str], rel: str) -> str:
    """The file that uses this one, of those that name it, your code's before your tests': "" when none could fail on it."""
    by = [name for name in by if name != rel and not _BUILDS.search(name)]
    if _PAPERS.match(PurePosixPath(rel).name):
        by = [name for name in by if is_test_file(name)]
    return min(by, key=lambda name: (is_test_file(name), name), default="")


def _written(root: Path, words: set[str], kind: str, quoted: bool = False, apart: bool = False) -> dict[str, list[str]]:
    """{each of these words that your files of this kind write: those files}, tracked or new. A word with no dot in it, or
    each word (quoted), counts only in quotes or as a part of a path; a suffix, only apart from a name (apart)."""
    found: dict[str, list[str]] = {}
    every = sorted(words, key=lambda word: (-len(word), word))  # the longest first, for the patterns to match
    for start in range(0, len(every), _MOST):  # a command line holds only so many
        some = every[start:start + _MOST]
        either = "|".join(re.escape(word) for word in some)
        plain = re.compile(rf"(?:(?<!\w)|(?<=%s)|(?<=%d))({either})(?![\w(])" if apart else rf"(?<![\w.-])({either})(?![\w(])")
        marked = re.compile(rf"(?<=['\"/])({either})(?=['\"/])")
        asked = ["-E", "-e", "['\"/](" + "|".join(re.sub(r"([][.{}()*+?|^$\\])", r"\\\1", word) for word in some) + ")['\"/]"] \
            if quoted else ["-F", *(part for word in some for part in ("-e", word))]
        try:
            said = gitdiff.git(root, "grep", "--untracked", "-z", "-I", *asked, "--", kind, *gitdiff.not_yours([".llmproof"]))
        except gitdiff.GitError:  # its answer when none does
            continue
        for line in said.split("\n"):
            rel, _, text = line.partition("\0")
            for word in {*marked.findall(text), *(() if quoted else (word for word in plain.findall(text) if "." in word))}:
                if rel not in found.setdefault(word, []):
                    found[word].append(rel)
    return found


def _old_and_new(root: Path, rel: str, base_sha: str) -> tuple[str | None, str | None]:
    """A file's text in the old commit and now: None where there is none that can be read."""
    old = new = None
    try:
        old = gitdiff.show(root, base_sha, rel)
    except gitdiff.GitError:
        pass
    try:
        new = (root / rel).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        pass
    return old, new


def _means_more(root: Path, rel: str, base_sha: str) -> bool:
    """Whether what a Python file does changed, not its comments and docstrings alone. Of the new ones, only a
    conftest.py: nothing of yours asked for the others before."""
    old, new = _old_and_new(root, rel, base_sha)
    try:
        return rel.endswith("conftest.py") if old is None else new is None or not same_code(ast.parse(old), ast.parse(new))
    except (SyntaxError, ValueError):
        return True


def _shares(root: Path, rel: str, base_sha: str) -> bool:
    """Whether the change altered or took away something the tests of a file of yours share: a fixture, a constant, an
    import. Its tests are the change's own where it edited them, and what it only added was no part of them before. A
    file that no longer parses has lost it all."""
    old, new = _old_and_new(root, rel, base_sha)
    if old is None or new is None:
        return False
    try:
        before = _shared(ast.parse(old))
    except (SyntaxError, ValueError):
        return False  # none of its tests ran before either
    try:
        after = _shared(ast.parse(new))
    except (SyntaxError, ValueError):
        return True
    return any(after.get(name) != code for name, code in before.items())


def _shared(tree: ast.Module) -> dict[str, str]:
    """A test file's code besides its tests, as {its name: its code}."""
    return {**loose_code(tree), **{name: ast.dump(node) for name, node in functions_in(tree)
                                   if not name.rsplit(".", 1)[-1].startswith("test")}}


def _sets_pytest(root: Path, rel: str, base_sha: str) -> bool:
    """Whether what pytest reads of one of your settings files changed: a version, or a dependency, is no part of it."""
    old, new = _old_and_new(root, rel, base_sha)
    return _part(old or "", _SETTINGS[rel]) != _part(new or "", _SETTINGS[rel])


def _part(text: str, start: str | None) -> list[str]:
    """The lines of the sections of a settings file whose headers start so, or all of it (None), comments aside."""
    lines, inside = [], start is None
    for line in (line.strip() for line in text.splitlines()):
        if start is not None and re.match(r"\[\[?(?![\"'])[^,]*\]\]?\s*(?:#.*)?$", line):  # not an item of a list
            inside = line.startswith(start)
        if inside and line and not line.startswith(("#", ";")):
            lines.append(line)
    return lines
