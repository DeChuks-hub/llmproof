"""What a change imports that isn't there: a name your module doesn't have, a module your package doesn't have, a name
nothing defines, or a package that isn't installed and that no dependency file of yours asks for.

Found on 23 December 2026: an agent writes imports from memory, and one of something that never existed stopped the
check, or got a note at most, as if this machine were why. A new file that no machine can load was HELD when anything
else in the change ran.
"""

from __future__ import annotations

import sys

import pytest

from llmproof import absent
from llmproof.engine import Options, check


def _check(repo, **options):
    return check(Options(path=str(repo), python=sys.executable, **{"examples": 20, "jobs": 1, "mutants": False, **options}))


def _found(result) -> list:
    return [(f.kind, f.function, f.file, f.line) for f in result.findings]


HELPERS = "def slug(s: str) -> str:\n    return s.lower().replace(' ', '-')\n"
URL = "\n\n\ndef url(title: str) -> str:\n    return '/p/' + title\n"
PROJECT = "[project]\nname = 'shop'\nversion = '1'\ndependencies = ['requests>=2']\n"
CALC = "def double(x: int) -> int:\n    return x * 2\n"
NEVER = {
    # a new file: what it needs is missing from your own code, or from every file, on any machine
    "name": ({"helpers.py": HELPERS}, {"posts.py": "from helpers import slugify" + URL},
             ("crash", "posts", "posts.py", 1), "helpers.py has no slugify; the closest name it has is slug"),
    "attribute": ({"helpers.py": HELPERS}, {"posts.py": "import helpers\n\nBASE = helpers.slugify('A B')" + URL},
                  ("crash", "posts", "posts.py", 3), "helpers.py has no slugify; the closest name it has is slug"),
    "module": ({"app/__init__.py": "", "app/shop.py": CALC}, {"app/posts.py": "from app.text import slug" + URL},
               ("crash", "app.posts", "app/posts.py", 1), "your project has no app/text.py"),
    "undefined": ({"helpers.py": HELPERS}, {"posts.py": "def url(title: Optional[str]) -> str:\n    return title or ''\n"},
                  ("crash", "posts", "posts.py", 1), "nothing in posts.py defines Optional (from typing import Optional)"),
    # no other file imports these yet: but no program hands a file of a package its names, or gives one a constant
    "undefined-in-a-package": ({"app/__init__.py": "", "app/shop.py": CALC}, {"app/posts.py": "BASE = site_url + '/p'" + URL},
                               ("crash", "app.posts", "app/posts.py", 1), "nothing in app/posts.py defines site_url"),
    "undefined-constant": ({"helpers.py": HELPERS}, {"posts.py": "BASE = SITE_URL + '/p'" + URL},
                           ("crash", "posts", "posts.py", 1), "nothing in posts.py defines SITE_URL"),
    # a package: the change imports it, no dependency file names it, and it isn't installed here
    "package": ({"pyproject.toml": PROJECT, "calc.py": CALC},
                {"calc.py": "from fastmathx import multiply\n\n\ndef double(x: int) -> int:\n    return multiply(x, 2)\n"},
                ("changed", "calc", "calc.py", 1), "fastmathx isn't installed here, and pyproject.toml doesn't ask for it"),
    "package-in-a-new-file": ({"requirements.txt": "requests\n", "calc.py": CALC}, {"maths.py": "import fastmathx" + URL},
                              ("crash", "maths", "maths.py", 1),
                              "fastmathx isn't installed here, and requirements.txt doesn't ask for it"),
}


@pytest.mark.parametrize("case", NEVER)
def test_an_import_of_something_that_is_not_there_is_proven(make_repo, case):
    files, changes, finding, why = NEVER[case]
    result = _check(make_repo(files, changes))
    assert _found(result) == [finding], (result.stopped, result.notes)
    assert ("not there", why) in result.findings[0].facts, result.findings[0].facts
    assert not result.stopped


PERHAPS = {
    # something else than the change may be why, so it is said, and never called proof
    "ignored-by-git": ({".gitignore": "_build_info.py\n", "app/__init__.py": "", "app/shop.py": CALC},
                       {"app/about.py": "from app._build_info import commit" + URL}),
    "made-from-a-source": ({"app/__init__.py": "", "app/shop.py": CALC, "app/orders.proto": "syntax = 'proto3';\n"},
                           {"app/about.py": "from app.orders import Order" + URL}),
    "makes-its-names": ({"helpers.py": HELPERS + "\n\nfor _name in ('up', 'down'):\n    globals()[_name] = slug\n"},
                        {"posts.py": "from helpers import left" + URL}),
    "defined-on-one-system": ({"helpers.py": "import sys\n\nif sys.platform == 'nowhere':\n    def slug(s):\n        return s\n"},
                              {"posts.py": "from helpers import slug" + URL}),
    "declared": ({"pyproject.toml": PROJECT.replace("requests>=2", "fast-mathx"), "calc.py": CALC},
                 {"calc.py": "from fastmathx import multiply\n\n\ndef double(x: int) -> int:\n    return multiply(x, 2)\n"}),
    "declared-by-the-change": ({"pyproject.toml": PROJECT, "calc.py": CALC},
                               {"pyproject.toml": PROJECT.replace("requests>=2", "fast-math-lib"),
                                "calc.py": "from fastmathx import multiply\n\n\ndef double(x: int) -> int:\n    return multiply(x, 2)\n"}),
    "declared-under-another-name": ({"requirements.txt": "opencv-python-headless\n", "calc.py": CALC},
                                    {"maths.py": "import cv2" + URL}),
    "used-before": ({"pyproject.toml": PROJECT, "calc.py": CALC, "old.py": "def f(x: int) -> int:\n    import fastmathx\n    return x\n"},
                    {"maths.py": "import fastmathx" + URL}),
    "nothing-declared-anywhere": ({"calc.py": CALC}, {"maths.py": "import fastmathx" + URL}),
    "no-dependencies-here": ({"requirements.txt": "nothere\n", "calc.py": CALC, "old.py": "import nothere\n"},
                             {"maths.py": "import fastmathx" + URL}),
    "handed-its-names-by-your-code": (
        {"settings/__init__.py": "from pathlib import Path\nfrom runpy import run_path\n\nBASE_DIR = Path(__file__).parent\n"
                                 "for _part in BASE_DIR.glob('*_part.py'):\n"
                                 "    globals().update(run_path(str(_part), {'BASE_DIR': BASE_DIR}))\n", "calc.py": CALC},
        {"settings/urls_part.py": "STATIC = BASE_DIR / 'static'" + URL}),
    "handed-its-names-by-a-program": ({"calc.py": CALC}, {"macro.py": "SHEET = workbook.active" + URL}),
    "handed-a-constant-by-libreoffice": ({"calc.py": CALC}, {"macro.py": "DOC = XSCRIPTCONTEXT.getDocument()" + URL}),
    "a-host-program-has-it": ({"pyproject.toml": PROJECT, "calc.py": CALC}, {"addon.py": "import bpy" + URL}),
}


@pytest.mark.parametrize("case", PERHAPS)
def test_an_import_this_machine_may_be_why_of_is_no_proof(make_repo, case):
    result = _check(make_repo(*PERHAPS[case]))
    assert not result.findings, _found(result)


def test_a_new_function_that_imports_something_your_module_does_not_have_crashes(make_repo):
    # found as it is called: nothing of the file is wrong as it loads
    later = "def url(title: str) -> str:\n    from helpers import slugify\n    return '/p/' + slugify(title)\n"
    result = _check(make_repo({"helpers.py": HELPERS}, {"posts.py": later}))
    assert _found(result) == [("crash", "posts.url", "posts.py", 2)], (result.stopped, result.notes)
    assert ("not there", "helpers.py has no slugify; the closest name it has is slug") in result.findings[0].facts
    # one of a package that isn't installed here says nothing about the function
    result = _check(make_repo({"calc.py": CALC}, {"maths.py": later.replace("helpers", "fastmathx")}, "package"))
    assert not result.findings, _found(result)


def test_the_standard_modules_are_known_where_python_keeps_no_list_of_them(monkeypatch):
    monkeypatch.delattr(sys, "stdlib_module_names", raising=False)  # as on Python 3.9
    absent._standard.cache_clear()
    try:
        names = absent._standard()
        assert {"json", "sys", "asyncio", "tomllib", "winreg"} <= names and "pytest" not in names
    finally:
        absent._standard.cache_clear()


def test_what_a_dependency_file_asks_for_is_matched_by_more_than_its_exact_name():
    def asked(name: str, text: str) -> bool:
        return absent.asks_for(name, text)

    assert asked("yaml", "PyYAML==6.0") and asked("bs4", "beautifulsoup4") and asked("PIL", "pillow >= 9")
    assert asked("rest_framework", "djangorestframework") and asked("sklearn", "scikit-learn")
    assert asked("ruamel", "ruamel.yaml") and asked("google", "protobuf>=4")
    assert not asked("fastmathx", "requests\nnumpy") and not asked("yaml", "requests")
