"""Reading the diff and finding the functions it changed."""

from __future__ import annotations

import ast

import pytest

from llmproof import gitdiff, targets
from llmproof.targets import changed_tests, find_targets, module_name

DIFF = """diff --git a/shop/pricing.py b/shop/pricing.py
index 1111111..2222222 100644
--- a/shop/pricing.py
+++ b/shop/pricing.py
@@ -3 +3,2 @@ def total():
-    return 1
+    x = 2
+    return x
@@ -10,2 +11,0 @@ def other():
-    pass
-    pass
diff --git a/new.py b/new.py
new file mode 100644
--- /dev/null
+++ b/new.py
@@ -0,0 +1,3 @@
+a = 1
+b = 2
+c = 3
"""


def test_parse_diff_reads_added_changed_and_removed_lines():
    files = gitdiff.parse_diff(DIFF)
    assert [(f.path, f.old_path) for f in files] == [("shop/pricing.py", "shop/pricing.py"), ("new.py", None)]
    assert files[0].lines == {3, 4} and files[0].deletions == {11}
    assert files[1].lines == {1, 2, 3}


def test_module_names_follow_packages(tmp_path):
    (tmp_path / "src" / "app" / "core").mkdir(parents=True)
    for rel in ("src/app/__init__.py", "src/app/core/__init__.py"):
        (tmp_path / rel).write_text("", encoding="utf-8")
    assert module_name(tmp_path, "src/app/core/rules.py") == ("app.core.rules", "src")
    assert module_name(tmp_path, "src/app/__init__.py") == ("app", "src")
    assert module_name(tmp_path, "tools/run.py") == ("run", "tools")


def test_relative_imports_reach_into_folders_without_an_init(tmp_path):
    # Found on a real repository: routes/chat.py imported ..models, so api/ is a namespace package.
    routes = tmp_path / "claude-tooling" / "app" / "api" / "routes"
    routes.mkdir(parents=True)
    (routes / "__init__.py").write_text("", encoding="utf-8")
    (routes / "chat.py").write_text("from ..models.schemas import Message\n", encoding="utf-8")
    assert module_name(tmp_path, "claude-tooling/app/api/routes/chat.py") == ("api.routes.chat", "claude-tooling/app")
    (routes / "deep.py").write_text("from ....up import x\n", encoding="utf-8")  # never past a folder like claude-tooling
    assert module_name(tmp_path, "claude-tooling/app/api/routes/deep.py") == ("app.api.routes.deep", "claude-tooling")


CALC = '''RATE = 2


def double(x: int) -> int:
    """Twice x."""
    return x * RATE


def same(x: int) -> int:
    """Old words."""
    return x


def untouched(x: int) -> int:
    return x + 1
'''


def test_changed_functions_include_users_of_a_changed_constant_but_not_docstring_edits(make_repo):
    repo = make_repo({"pkg/__init__.py": "", "pkg/calc.py": CALC},
                     {"pkg/calc.py": CALC.replace("RATE = 2", "RATE = 3").replace("Old words.", "New words.")})
    base = gitdiff.resolve_base(repo)
    assert base.ref == "HEAD"
    found, notes = find_targets(repo, gitdiff.changed_files(repo, base.sha), base.sha)
    assert [t.qualname for t in found] == ["double"] and notes == []
    double = found[0]
    assert double.reason == "uses RATE, which changed"
    assert double.module == "pkg.calc" and double.in_base and double.consts["int"] == []


def test_a_function_that_lost_its_last_line_to_what_follows_it_is_changed(make_repo):
    """The diff puts the new lines in the place of the old one, and they stand outside the function."""
    before = "class Cart:\n    def __init__(self, price):\n        self.price = price\n        self.total = price * 2\n\n\ndef last(x):\n    y = x + 1\n    return y\n"
    after = before.replace("        self.total = price * 2\n", "\n    def total(self):\n        return self.price * 2\n").replace(
        "    return y\n", "\n\nLIMIT = 3\n")
    repo = make_repo({"shop.py": before}, {"shop.py": after})
    base = gitdiff.resolve_base(repo)
    found, _ = find_targets(repo, gitdiff.changed_files(repo, base.sha), base.sha)
    assert sorted((t.qualname, t.reason) for t in found) == [("Cart.__init__", "changed"), ("Cart.total", "changed"), ("last", "changed")]


def test_of_two_functions_with_one_name_only_the_one_that_changed_counts(make_repo):
    """As singledispatch's: each of them is called ``_``, and the old version's last one isn't the others' old code."""
    before = ("import functools\n\n\n@functools.singledispatch\ndef show(x):\n    return str(x)\n\n\n"
              "@show.register\ndef _(x: int):\n    return hex(x)\n\n\n@show.register\ndef _(x: list):\n    return ', '.join(x)\n\n\n"
              "def other(x):\n    return x + 1\n")
    repo = make_repo({"shop.py": before}, {"shop.py": before.replace("return x + 1", "return x + 2")})
    base = gitdiff.resolve_base(repo)
    found, _ = find_targets(repo, gitdiff.changed_files(repo, base.sha), base.sha)
    assert [(t.qualname, t.reason) for t in found] == [("other", "changed")]


def test_an_edited_comment_does_not_hide_that_the_function_uses_what_changed(make_repo):
    before = "LIMIT = 10\n\n\ndef capped(x):\n    # at most ten\n    return min(x, LIMIT)\n\n\ndef plain(x):\n    # as it is\n    return x\n"
    repo = make_repo({"shop.py": before},
                     {"shop.py": before.replace("= 10", "= 5").replace("at most ten", "at most five").replace("as it is", "as given")})
    base = gitdiff.resolve_base(repo)
    found, _ = find_targets(repo, gitdiff.changed_files(repo, base.sha), base.sha)
    assert [(t.qualname, t.reason) for t in found] == [("capped", "uses LIMIT, which changed")]


@pytest.mark.parametrize("old, new, kept", [
    ("class A:\n    def __init__(self):\n        self.size = 1\n        self._own = 2\n", "class A:\n    size = 1\n",
     {"A": {"names": ["size"], "fields": True}}),
    ("class A:\n    def f(self):\n        return 1\n", "class A:\n    def f(self):\n        self.count, other.name = 1, 2\n        self.of.what = 3\n        self.n += 1\n",
     {"A": {"names": ["count", "n", "name"], "fields": True}}),
    ("class A:\n    def f(self):\n        return 1\n", "class A:\n    def f(self):\n        object.__setattr__(self, 'size', 1)\n        setattr(self, 'n', 2)\n",
     {"A": {"names": ["n", "size"], "fields": True}}),
    ("@dataclass\nclass A:\n    x: int\n    y: int = 2\n    LIMIT: ClassVar[int] = 3\n", "@dataclass\nclass A:\n    x: int\n",
     {"A": {"names": ["x", "y"], "fields": False}}),
    ("class A(BaseModel):\n    x: int = 1\n", "class A(BaseModel):\n    x: int = 2\n", {"A": {"names": ["x"], "fields": True}}),
    ("class A:\n    size: int\n    LIMIT: int = 3\n", "class A:\n    size: int\n    LIMIT: int = 4\n", {"A": {"names": ["size"], "fields": True}}),  # its own, for all of them
    ("class A:\n    x = 1\n\n\nclass B:\n    y = 1\n", "class A:\n    x = 1\n\n\nclass C:\n    y = 1\n", {}),
    (None, "class A:\n    x = 1\n", {}),
])
def test_what_either_version_keeps_on_the_objects_of_a_class_the_change_touched(old, new, kept):
    assert targets.kept_on_objects(ast.parse(old) if old else None, ast.parse(new)) == kept


def test_test_files_and_files_that_do_not_parse_are_not_targets(make_repo):
    repo = make_repo({"app.py": "def f():\n    return 1\n"},
                     {"app.py": "def f(:\n", "tests/test_app.py": "def test_f():\n    assert True\n"})
    base = gitdiff.resolve_base(repo)
    found, notes = find_targets(repo, gitdiff.changed_files(repo, base.sha), base.sha)
    assert found == []
    assert notes and "app.py does not parse" in notes[0]


def test_virtualenvs_and_llmproof_output_never_count_as_changes(make_repo):
    repo = make_repo({"app.py": "def f():\n    return 1\n"},
                     {".venv/Lib/site-packages/lib.py": "def g():\n    pass\n",
                      ".llmproof/findings/test_x.py": "x = 1\n"})
    head = gitdiff.git(repo, "rev-parse", "HEAD").strip()
    assert gitdiff.changed_files(repo, head, exclude=[".llmproof"]) == []
    with pytest.raises(gitdiff.GitError, match="nothing to compare"):
        gitdiff.resolve_base(repo, exclude=[".llmproof"])


def test_the_base_version_is_exported_whole_and_exactly_as_committed(make_repo, tmp_path):
    # Found on a real repository: the old code read docs/.../api_sidebar.js, which the export had
    # left out, so the old version raised FileNotFoundError only inside llmproof.
    repo = make_repo({"app.py": "X = 1\n", "docs/sidebar.js": "var a = 1;\n", "queries/all.sql": "select 1;\n",
                      "version.txt": "$Format:%h$\n", ".gitattributes": "docs/* export-ignore\nversion.txt export-subst\n"})
    dest = tmp_path / "base"
    gitdiff.export_tree(repo, gitdiff.resolve_base(repo, "HEAD").sha, dest)
    exported = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
    assert exported == [".gitattributes", "app.py", "docs/sidebar.js", "queries/all.sql", "version.txt"]
    assert (dest / "version.txt").read_text(encoding="utf-8").strip() == "$Format:%h$"  # git archive rewrites this


CART = '''import functools
from abc import abstractmethod


class Cart:
    def __getattr__(self, name):
        return 0

    @property
    def size(self) -> int:
        return 1

    @functools.cached_property
    def total(self) -> int:
        return 2

    @abstractmethod
    def pay(self) -> None:
        return None

    @functools.lru_cache(maxsize=None)
    def cached(self, n: int) -> int:
        return n

    def count(self) -> int:
        return 3
'''


def test_functions_llmproof_cant_call_as_written_are_not_targets(make_repo):
    # G4: a name Python calls on its own (__getattr__) and an abstract method are left out; a decorator that is a call
    # (lru_cache(...)) leaves its function in, and a property, however it is spelled, is read on an object (obj.size).
    changed = CART.replace("return 0", "return -1").replace("return 1", "return 10").replace("return 2", "return 20")
    changed = changed.replace("return None", "return 0").replace("return n\n", "return n + 1\n").replace("return 3", "return 30")
    repo = make_repo({"cart.py": CART}, {"cart.py": changed})
    base = gitdiff.resolve_base(repo)
    found, _ = find_targets(repo, gitdiff.changed_files(repo, base.sha), base.sha)
    assert [t.qualname for t in found] == ["Cart.size", "Cart.total", "Cart.cached", "Cart.count"]


TESTS = ("class TestCart:\n    def test_add(self):\n        assert 1\n\n    def test_pay(self):\n        assert 2\n\n\n"
         "def test_free():\n    assert 3\n")


def test_the_tests_a_change_touches_are_named_the_way_pytest_names_them(make_repo):
    # G4: a changed test in a class is named class and all, and a changed test file that doesn't parse names none.
    repo = make_repo({"test_cart.py": TESTS, "test_broken.py": "def test_x():\n    pass\n"},
                     {"test_cart.py": TESTS.replace("assert 2", "assert 2 == 2"), "test_broken.py": "def test_x(:\n"})
    base = gitdiff.resolve_base(repo)
    assert changed_tests(repo, gitdiff.changed_files(repo, base.sha)) == ["test_cart.py::TestCart::test_pay"]
