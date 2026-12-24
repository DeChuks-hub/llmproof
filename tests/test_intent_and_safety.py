"""Intent, secret scrubbing, shrinking, the old-code stand-ins, and Markdown that cannot ping anyone."""

from __future__ import annotations

import ast
import json
import threading
import time
import types
from pathlib import Path

from conftest import git
from llmproof import engine, gitdiff, report, sandbox, simpler
from llmproof.engine import Finding, Result
from llmproof.intent import Intent, gather, last_prompt


def test_intent_names_functions_by_their_words():
    intent = Intent("apply_discount: accept discounts given as percentages, like 20 for 20%")
    assert intent.mentions("apply_discount") == "apply_discount"
    assert Intent("Let the cart total ignore removed items").mentions("Cart.total") == "total"
    assert Intent("Fix how we apply discounts").mentions("apply_discount") == "apply discount"
    assert Intent("Rewrite the README").mentions("bulk_price") is None
    assert Intent("fix it").mentions("it") is None  # names this short are too common to match
    assert Intent("New Cart class").mentions("Cart.__init__") == "cart"


def test_a_name_written_with_its_module_or_class_before_it_is_named():
    # SWE-bench astropy-14508: the issue says the root issue is "the `io.fits.Card._format_float()` function", which
    # is the module astropy.io.fits.card's function _format_float. The accepted fix changes it, as asked.
    issue = Intent("I've investigated the source code and the root issue is the `io.fits.Card._format_float()` "
                   "function which creates a `value_str` of `0.009124999999999999`")
    assert issue.mentions("_format_float", "astropy.io.fits.card") == "_format_float"
    assert issue.mentions("Card._format_float", "astropy.io.fits.card") == "card._format_float"
    assert issue.mentions("_format_float", "astropy.io.ascii.core") is None  # card is not a part of its module
    assert issue.mentions("_format_float") is None  # nor of a function's that comes with no module
    # Another library's function with the same name is never yours
    assert Intent("Build the path with os.path.join").mentions("join", "shop.paths") is None
    assert Intent("Build the path with os.path.join").mentions("join", "os.path") == "join"
    assert Intent("Make shop.pricing.bulk_price round up").mentions("bulk_price", "shop.pricing") == "bulk_price"


def test_a_task_that_keeps_behaviour_never_hides_a_change():
    # "Tidy up" asks for the same behaviour, so a change in shipping is a regression to report.
    assert Intent("Tidy up the shipping calculation").mentions("shipping") is None
    assert Intent("Refactor apply_discount. No behaviour change.").mentions("apply_discount") is None
    assert Intent("Add type hints to bulk_price").mentions("bulk_price") is None
    assert Intent("Speed up bulk_price.\nbulk_price: accept a currency").mentions("bulk_price") == "bulk_price"
    # A word in a function's name isn't the word: "format_float should ..." asks for a change to format_float
    assert Intent("format_float should give the shortest text").mentions("format_float") == "format_float"
    assert Intent("clean_name should keep accents").mentions("clean_name") == "clean_name"
    assert Intent("Reformat format_float").mentions("format_float") is None


def test_a_setting_is_a_name_written_with_an_underscore_in_a_sentence_that_asks_for_a_change():
    found = engine._UNDERSCORED.findall("If `rst_prolog` is set, merge(combine_attrs='override') and app.config.locale_dirs")
    assert found == ["rst_prolog", "combine_attrs", "locale_dirs"]
    assert engine._UNDERSCORED.findall("a _private name, __dunder__, snake_ and a plain word") == []
    eng = engine._Run.__new__(engine._Run)
    eng.intent, eng.setting_words = Intent(), None
    eng.intent.add("task", "Fix rst_prolog headings.\nTidy the docs for html_theme.")
    assert eng._settings_named() == {"rst_prolog": "rst_prolog"}  # a tidying sentence asks for no change


def test_other_test_files_get_twice_the_chosen_tests_time_a_minute_at_least_and_half_the_budget_left():
    def first_timeout(baseline: float, suite_timeout: float = 600.0, budget_left: float | None = None) -> float:
        eng = engine._Run.__new__(engine._Run)
        eng.o = engine.Options(suite_timeout=suite_timeout, budget=0.0 if budget_left is None else 300.0)
        eng.result = Result()
        eng.result.stats.phases["baseline"] = baseline
        eng.failures, eng.away, eng.asked_hidden = {}, {}, {}
        eng.deadline = None if budget_left is None else time.monotonic() + budget_left
        given: list = []
        eng._ran_files, eng._related_files = lambda: set(), lambda ran: ["tests/test_other.py"]
        eng._out_of_time, eng.note = lambda: False, lambda text: None
        eng.ws = types.SimpleNamespace(file=lambda kind, data: Path(kind))
        eng._outcomes = lambda files, selection, extra, timeout: \
            given.append(timeout) or {"tests/test_other.py::test_x": {"outcome": "passed"}}
        eng._related_round()
        assert eng.related_rank == {"tests/test_other.py": 1}
        return given[0]

    assert 199 < first_timeout(100.0) <= 200  # twice the 100 seconds your chosen tests took
    assert 59 < first_timeout(5.0) <= 60  # a minute at least
    assert 29 < first_timeout(100.0, suite_timeout=30.0) <= 30  # one --suite-timeout at most
    assert 44 < first_timeout(100.0, budget_left=100.0) <= 45  # half what --budget leaves, less its 10-second reserve


def test_other_test_files_run_side_by_side_as_jobs_allows_and_keep_the_order_they_were_chosen_in():
    # One process after another, they took 30 to 84 s of a SWE-bench case, whose median was 82 s (run 50863729042).
    files = [f"tests/test_{name}.py" for name in "hgfedcba"]  # the likeliest first: two batches of four
    together = threading.Barrier(2, timeout=30)  # passed only when both batches run at once

    def outcomes(batch, selection, extra, timeout):
        together.wait()
        if batch == files[:4]:
            time.sleep(0.2)  # the likeliest files end last
        found = {f"{rel}::test_x": {"outcome": "failed"} for rel in reversed(batch)}
        return dict(found, **{f"{batch[0]}::test_y": {"outcome": "passed"}})

    eng = engine._Run.__new__(engine._Run)
    eng.o, eng.deadline, eng.result, eng.failures = engine.Options(jobs=2), None, Result(), {}
    eng.away, eng.asked_hidden = {}, {}
    eng._ran_files, eng._related_files = lambda: set(), lambda ran: files
    eng._out_of_time, eng.note = lambda: False, lambda text: None
    eng.ws = types.SimpleNamespace(file=lambda kind, data: Path(kind))
    eng._outcomes = outcomes
    assert eng._related_round() == [f"{rel}::test_x" for rel in sorted(files[:4]) + sorted(files[4:])]
    assert eng.related_rank == {rel: rank for rank, rel in enumerate(files, 1)} and eng.result.stats.related == 8
    # A batch whose turn comes when the time is up is not run, nor counted.
    ran: list = []
    eng.o = engine.Options(jobs=1)
    eng._outcomes = lambda batch, selection, extra, timeout: \
        ran.append(batch) or {f"{rel}::test_x": {"outcome": "passed"} for rel in batch}
    eng._out_of_time = lambda: bool(ran)  # up once the first batch has run
    assert eng._related_round() == [] and ran == [files[:4]] and list(eng.related_rank) == files[:4]


def test_another_test_file_counts_as_run_once_a_test_of_its_ended_and_a_batch_the_time_cut_short_keeps_its_failures():
    # SWE-bench, 21 December: a batch of xarray-7393's other test files that the time cut short lost every result in
    # it, the failures that proved the wrong patch wrong among them, and still counted its four files as run (run
    # 50872329251 found 6 broken tests in files 5 to 8 of 12; run 50882807125, 2 more in files 2 and 4)
    files = [f"tests/test_{name}.py" for name in "abcdef"]

    def outcomes(batch, selection, extra, timeout):
        if batch == files[:4]:  # stopped in its third file: what had ended by then
            return {f"{files[1]}::test_a": {"outcome": "failed", "failure": "assert 7 == 6"},
                    f"{files[0]}::test_a": {"outcome": "passed"}}
        return {f"{files[5]}::test_b": {"outcome": "skipped"}}  # none of files[4]'s tests ran: it can't be imported

    eng = engine._Run.__new__(engine._Run)
    eng.o, eng.deadline, eng.result, eng.failures = engine.Options(jobs=1), None, Result(), {}
    eng.away, eng.asked_hidden = {}, {}
    eng._ran_files, eng._related_files = lambda: set(), lambda ran: files
    eng._out_of_time, eng.note = lambda: False, lambda text: None
    eng.ws = types.SimpleNamespace(file=lambda kind, data: Path(kind))
    eng._outcomes = outcomes
    assert eng._related_round() == [f"{files[1]}::test_a"]
    # each failure as the run that found it gave it: what _broken chooses its places in the copy of the old
    # commit by (a failure that names a file the change made)
    assert eng.failures == {f"{files[1]}::test_a": "assert 7 == 6"}
    assert eng.related_rank == {files[0]: 1, files[1]: 2, files[5]: 3} and eng.result.stats.related == 3
    # the report names them, and the files chosen that didn't run: on SWE-bench, whether a developer test a wrong patch
    # fails sat in a file llmproof ran, in one it chose and had no time for, or in one it never chose (22 December)
    assert eng.result.stats.related_files == [files[0], files[1], files[5]]
    assert eng.result.stats.related_unrun == files[2:5]


def test_a_run_stopped_at_its_time_limit_keeps_the_outcomes_of_the_tests_that_ended_before(tmp_path, monkeypatch):
    import sys

    read: list = []
    lines = engine._ended_tests
    monkeypatch.setattr(engine, "_ended_tests", lambda path: read.append(path) or lines(path))
    tests = ("import os\nimport time\n\nimport pytest\n\n\n@pytest.fixture\ndef cleans_up_forever():\n    yield\n"
             "    time.sleep(600)\n\n\n@pytest.fixture\ndef ends_the_process():\n    yield\n    os._exit(3)\n\n\n"
             "def test_not_chosen():\n    assert 0\n\n\ndef test_passes():\n    pass\n\n\n"
             "def test_fails():\n    assert 7 == 6\n\n\ndef test_skips():\n    pytest.skip('not here')\n\n\n")
    (tmp_path / "test_some.py").write_text(tests, encoding="utf-8")
    eng = engine._Run.__new__(engine._Run)
    eng.root, eng.python, eng.pytest_options = tmp_path, sys.executable, []
    eng.scope = eng.targets = eng.asides = []
    eng.o, eng.ws = engine.Options(), sandbox.Workspace()
    every = {"test_some.py::test_passes": "passed", "test_some.py::test_fails": "failed",
             "test_some.py::test_skips": "skipped"}
    chosen = eng.ws.file("select", [*every, "test_some.py::test_fails_then_cleans_up_forever",
                                    "test_some.py::test_passes_then_ends_the_process", "test_some.py::test_never_reached"])

    def outcomes(last: str, timeout: float) -> dict:
        (tmp_path / "test_some.py").write_text(tests + last + "\n\n\ndef test_never_reached():\n    pass\n",
                                               encoding="utf-8")
        found = eng._outcomes(["test_some.py"], chosen, {}, timeout)
        return {nodeid: test["outcome"] for nodeid, test in found.items()}

    try:
        started = time.monotonic()  # a run that ends writes its record, the one read
        whole = eng._outcomes(["test_some.py"], chosen, {}, 120.0)
        took = time.monotonic() - started
        assert {nodeid: test["outcome"] for nodeid, test in whole.items()} == dict(every, **{"test_some.py": "passed"})
        assert read == [] and whole.pop("test_some.py")["outcome"] == "passed"  # the file loaded: said once a run ends
        assert "assert 7 == 6" in whole["test_some.py::test_fails"]["failure"]
        # Stopped at its time limit as a test that failed cleans up: that test failed, whatever its clean-up does
        started = time.monotonic()
        cut = outcomes("def test_fails_then_cleans_up_forever(cleans_up_forever):\n    assert 8 == 9", 2 * took + 3.0)
        assert time.monotonic() - started < 2 * took + 60.0  # stopped, not waited for
        assert cut == dict(every, **{"test_some.py::test_fails_then_cleans_up_forever": "failed"}) and len(read) == 1
        ended = lines(read[0])
        assert "assert 8 == 9" in ended.pop("test_some.py::test_fails_then_cleans_up_forever")["failure"]
        assert ended == {nodeid: {"outcome": test["outcome"], "failure": test["failure"]} for nodeid, test in whole.items()}
        # A test that passed hasn't ended until its clean-up has: it may yet fail there
        assert outcomes("def test_passes_then_ends_the_process(ends_the_process):\n    pass", 120.0) == every
        assert len(read) == 2
    finally:
        eng.ws.cleanup()


def test_each_test_gets_its_line_as_it_ends_and_a_line_that_cannot_be_written_stops_them_not_the_run(monkeypatch):
    import io
    import sys

    from llmproof import _harness

    sys.modules.setdefault("llmproof_harness", _harness)  # the name the plugin imports the harness by, in a check's run
    from llmproof import _plugin

    def report(nodeid: str, when: str, failed: bool = False):
        return types.SimpleNamespace(nodeid=nodeid, when=when, failed=failed, skipped=False, user_properties=[],
                                     longreprtext="E   assert 7 == 6" if failed else "", duration=0.25)

    for name, value in (("_outcomes", {}), ("_failures", {}), ("_seconds", {}), ("_failed", [False]), ("_away", {}),
                        ("_reaches", [_plugin.Away.times])):  # as a test starts: none reached another machine yet
        monkeypatch.setattr(_plugin, name, value)
    written = io.StringIO()
    monkeypatch.setattr(_plugin, "_ended", [written])
    for when in ("setup", "call"):
        _plugin.pytest_runtest_logreport(report("t.py::passes", when))
    assert written.getvalue() == ""  # passed, but it hasn't ended: its clean-up may yet fail
    _plugin.pytest_runtest_logreport(report("t.py::passes", "teardown"))
    _plugin.pytest_runtest_logreport(report("t.py::fails", "call", failed=True))  # failed for good: written at once
    assert [json.loads(line) for line in written.getvalue().splitlines()] == [
        {"test": "t.py::passes", "outcome": "passed", "failure": ""},
        {"test": "t.py::fails", "outcome": "failed", "failure": "E   assert 7 == 6"}]

    class Full(io.StringIO):
        def write(self, text):
            raise OSError(28, "No space left on device")

    closed = io.StringIO()
    closed.close()  # by a test of yours, say
    for broken in (Full(), closed):
        monkeypatch.setattr(_plugin, "_ended", [broken])
        _plugin.pytest_runtest_logreport(report("t.py::later", "call", failed=True))
        assert _plugin._ended == [] and _plugin._outcomes["t.py::later"] == "failed"  # the record at the end still comes
        _plugin.pytest_runtest_logreport(report("t.py::last", "teardown"))
        assert _plugin._outcomes["t.py::last"] == "passed"


def test_a_stopped_runs_lines_give_each_tests_last_outcome_and_leave_out_a_line_cut_short(tmp_path):
    ended = tmp_path / "ended.json"
    ended.write_text('{"test": "t.py::a", "outcome": "failed", "failure": "E  assert 1"}\n[1]\n"t.py::c"\n'
                     '{"outcome": "passed"}\n{"test": "t.py::b", "outcome": "passed", "failure": ""}\n'
                     '{"test": "t.py::d", "outcome": "skipped"}\n'
                     '{"test": "t.py::a", "outcome": "failed", "failure": "E  assert 2"}\n'
                     '{"test": "t.py::e", "outcome": "pass', encoding="utf-8")
    assert engine._ended_tests(ended) == {"t.py::a": {"outcome": "failed", "failure": "E  assert 2"},
                                          "t.py::b": {"outcome": "passed", "failure": ""},
                                          "t.py::d": {"outcome": "skipped", "failure": ""}}
    assert engine._ended_tests(tmp_path / "missing.json") == {}
    ended.write_bytes(b'{"test": "t.py::a", "outcome": "\xff"}\n')
    assert engine._ended_tests(ended) == {}


def test_a_run_of_your_tests_ends_before_the_budgets_reserve_and_never_takes_more_than_a_suite_timeout():
    eng = engine._Run.__new__(engine._Run)
    eng.o, eng.deadline = engine.Options(suite_timeout=240.0, budget=300.0), None
    assert eng._run_limit() == 240.0  # no --budget: one --suite-timeout
    eng.deadline = time.monotonic() + 100.0
    assert 89 < eng._run_limit() <= 90  # the 100 seconds left, less the 10 kept to check and write what was found
    eng.deadline = time.monotonic() + 1000.0
    assert eng._run_limit() == 240.0
    eng.deadline = time.monotonic() + 5.0
    assert eng._run_limit() == 1.0  # past the reserve: a second, so the run ends at once and proves nothing


def test_test_files_beside_a_changed_file_or_in_a_tests_folder_above_it_are_near():
    homes = ["xarray/core", "sympy/core"]
    assert engine._nearness("sympy/core/tests/test_evalf.py", homes) == 2
    assert engine._nearness("xarray/tests/test_dataset.py", homes) == 1  # xarray keeps its tests above core
    assert engine._nearness("tests/test_misc.py", homes) == 1
    assert engine._nearness("sympy/printing/tests/test_latex.py", homes) == 0
    assert engine._nearness("tests/test_intl.py", ["."]) == 2  # a module at the root: every test is beside it


def test_a_changed_helper_ranks_the_test_files_that_name_a_function_calling_it_first(tmp_path):
    # xarray-7393's wrong patch (SWE-bench run 50817209567) changed Dataset._stack_once, which no test names: the other
    # test files that ran first were test_plot.py, test_plugins.py and test_backends.py, not those calling .stack()
    core = ("class Dataset:\n    def stack(self, dims):\n        return self._stack(dims)\n\n"
            "    def _stack(self, dims):\n        return self._stack_once(dims)\n\n"
            "    def _stack_once(self, dims):\n        return dims\n\n"
            "    def plot(self):\n        return self\n\n\ndef top(ds):\n    return ds._stack_once(1)\n")
    files = {"pkg/core.py": core,
             "tests/test_a_plot.py": "from pkg.core import Dataset\n\n\ndef test_plot():\n    assert Dataset().plot()\n",
             "tests/test_b_dataset.py": ("from pkg.core import Dataset\n\n\ndef test_stack():\n"
                                         "    assert Dataset().stack(1) == 1\n"),
             "tests/test_c_misc.py": "def test_misc():\n    assert stack_trace() is None\n"}
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    git(tmp_path, "init", "-q")
    assert engine._public_callers(core, {"_stack_once"}) == {"stack"}  # through _stack; top is 3 letters
    assert engine._public_callers(core, {"_plot"}) == set() and engine._public_callers("def (:", {"_x"}) == set()
    eng = engine._Run.__new__(engine._Run)
    eng.root, eng.o, eng.intent, eng.setting_words = tmp_path, engine.Options(related_tests=25), None, None
    eng.scope = eng.targets = [types.SimpleNamespace(module="pkg.core", rel="pkg/core.py", qualname="Dataset._stack_once")]
    eng.asides = []
    # test_c is near, and only near: stack_trace is not stack
    assert eng._related_files(set()) == ["tests/test_b_dataset.py", "tests/test_a_plot.py", "tests/test_c_misc.py"]


def _repo(tmp_path, files: dict) -> None:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    git(tmp_path, "init", "-q")


def _ranker(tmp_path, *targets):
    eng = engine._Run.__new__(engine._Run)
    eng.root, eng.o, eng.intent, eng.setting_words = tmp_path, engine.Options(related_tests=25), None, None
    eng.scope = eng.targets = [types.SimpleNamespace(module=module, rel=rel, qualname=qualname)
                               for module, rel, qualname in targets]
    eng.asides = []
    return eng


def test_a_test_named_for_the_changed_function_ranks_its_file_above_files_only_beside_it(tmp_path):
    # SWE-bench, 22 December: sphinx-7440's wrong patch changed make_glossary_term, and broke 5 tests in tests/test_intl.py
    # (test_text_glossary_term, test_gettext_glossary_terms, ...). Every test file of sphinx sits in a tests folder above
    # the change, so all scored the same, and the 25 run were the first by name: test_intl.py was never among them.
    _repo(tmp_path, {"sphinx/domains/std.py": "def make_glossary_term(env, text):\n    return text\n",
                     "tests/test_api_translator.py": "def test_html_translator():\n    pass\n",
                     "tests/test_build.py": "def test_build_all():\n    pass\n\n\ndef test_terminal():\n    pass\n",
                     "tests/test_intl.py": ("def test_text_inconsistency_warnings(app):\n    pass\n\n\n"
                                            "def test_gettext_glossary_terms(app):\n    pass\n"),
                     "tests/test_terms.py": "def test_glossary_terminal(app):\n    pass\n"})  # terminal: not term
    eng = _ranker(tmp_path, ("sphinx.domains.std", "sphinx/domains/std.py", "make_glossary_term"))
    assert eng._related_files(set()) == ["tests/test_intl.py", "tests/test_api_translator.py", "tests/test_build.py",
                                         "tests/test_terms.py"]
    # the words a test's name shares with a changed function: its name less a leading verb any function could start
    # with (two words or more, or one of 8 letters or more), and its module's name (two words or more): one word such
    # as dataset or numbers names half the tests of xarray or sympy
    def words(module, qualname):
        return engine._test_name_words(types.SimpleNamespace(module=module, qualname=qualname))

    assert words("sphinx.domains.std", "make_glossary_term") == {"glossary_term"}
    assert words("sklearn.utils._set_output", "_wrap_in_pandas_container") == {"wrap_in_pandas_container", "set_output"}
    assert words("sympy.matrices.matrices", "MatrixDeterminant._eval_det_bareiss") == {"det_bareiss"}
    assert words("sympy.core.numbers", "Float.__eq__") == set() and words("m", "hstack") == set()
    assert words("pkg.io", "getFooBar") == {"foo_bar"} and words("pkg.io", "parse_iso_date") == {"parse_iso_date"}
    assert words("pkg.m", "determinant") == {"determinant"} and words("pkg.m", "convert") == set()


def test_a_test_file_named_for_a_module_that_imports_the_changed_one_ranks_above_files_only_beside_it(tmp_path):
    # SWE-bench, 22 December: xarray-4629's wrong patches changed merge_attrs in xarray/core/merge.py and broke
    # TestDataset.test_copy in xarray/tests/test_dataset.py, which neither imports merge nor names merge_attrs; it
    # tests xarray/core/dataset.py, which imports merge. Every file in xarray/tests scored the same, and ran by name.
    _repo(tmp_path, {"pkg/core/merge.py": "def merge_attrs(attrs):\n    return attrs\n",
                     "pkg/core/dataset.py": "from .merge import (\n    merge_attrs,\n)\n\n\nclass Dataset:\n    pass\n",
                     "pkg/core/_concat.py": "import pkg.core.merge as m\n",
                     "pkg/core/plot.py": "from .merge_tools import merge_attrs\n",  # another module: merge_tools
                     "pkg/core/merge_tools.py": "def merge_attrs(a):\n    return a\n",
                     "pkg/tests/test_accessor.py": "def test_accessor():\n    pass\n",
                     "pkg/tests/test_concat.py": "def test_concat():\n    pass\n",
                     "pkg/tests/test_dataset.py": "from pkg import Dataset\n\n\ndef test_copy():\n    pass\n",
                     "pkg/tests/test_plot.py": "def test_plot():\n    pass\n"})
    eng = _ranker(tmp_path, ("pkg.core.merge", "pkg/core/merge.py", "merge_attrs"))
    assert eng._related_files(set()) == ["pkg/tests/test_concat.py", "pkg/tests/test_dataset.py",
                                         "pkg/tests/test_accessor.py", "pkg/tests/test_plot.py"]


def test_a_test_file_past_the_400th_by_name_can_be_chosen_among_your_other_test_files(tmp_path):
    # SWE-bench, 22 December: the test files llmproof chose from were the first 400 by name, and sympy has hundreds
    # more; sympy/utilities/tests/test_code_quality.py, which two wrong patches break, was never one to choose.
    files = {f"tests/test_a{n:03}.py": "def test_x():\n    pass\n" for n in range(400)}
    _repo(tmp_path, {**files, "pkg/m.py": "def go():\n    return 1\n",
                     "tests/test_zz.py": "from pkg.m import go\n\n\ndef test_go():\n    assert go() == 1\n"})
    eng = _ranker(tmp_path, ("pkg.m", "pkg/m.py", "go"))
    assert eng._related_files(set())[0] == "tests/test_zz.py"
    eng.chosen_tests = ["."]  # the whole suite ran: none is another test file, the 401st no more than the first
    assert eng._ran_files() >= {"tests/test_zz.py", "tests/test_a000.py"} and eng._related_files(eng._ran_files()) == []


QUALITY = '''from glob import glob
from os import walk
from os.path import join


def test_files():
    for folder, _, _ in walk("sympy"):
        for name in glob(join(folder, "*.py")):
            with open(name, encoding="utf-8") as f:
                assert not f.read().endswith("\\n\\n"), "File ends with more than 1 newline: " + name
'''


def test_a_test_that_reads_every_source_file_runs_first_among_your_other_test_files(tmp_path):
    # SWE-bench, 22 December: two wrong patches (sympy-13877 and sympy-20801) end a file with a blank line, which
    # sympy's test_code_quality.py::test_files fails on. It imports nothing changed, names nothing, and sits far from
    # the change, so it scored nothing and never ran. A test that reads every source file reads the changed ones too.
    _repo(tmp_path, {"sympy/matrices/matrices.py": "def det(m):\n    return m\n",
                     "sympy/matrices/tests/test_dense.py": "from sympy.matrices import matrices\n\n\ndef test_x():\n    pass\n",
                     "sympy/utilities/tests/test_code_quality.py": QUALITY,
                     "sympy/utilities/tests/test_data.py": ("from pathlib import Path\n\n\ndef test_data():\n"
                                                            "    for p in Path('data').rglob('*.json'):\n"
                                                            "        assert open(p).read()\n"),
                     "sympy/utilities/tests/test_style.py": QUALITY.replace("test_files", "test_style")})
    eng = _ranker(tmp_path, ("sympy.matrices.matrices", "sympy/matrices/matrices.py", "det"))
    assert eng._related_files(set()) == ["sympy/utilities/tests/test_code_quality.py",
                                         "sympy/utilities/tests/test_style.py", "sympy/matrices/tests/test_dense.py"]
    assert engine._reads_sources(QUALITY)
    assert not engine._reads_sources((tmp_path / "sympy/utilities/tests/test_data.py").read_text())  # no .py files
    assert not engine._reads_sources("import os\n\n\ndef test_x():\n    assert os.listdir('.')\n")  # reads none
    assert not engine._reads_sources("def test_x():\n    assert open('setup.py').read()\n")  # one file, no walk


def test_a_failure_names_a_changed_file_by_its_path_and_never_by_line_ends_a_checkout_converted(tmp_path):
    # sympy's test_code_quality.py writes the file it failed on as the folders it went through make it, ../ and all
    flat = "E   AssertionError: File ends with more than 1 newline: /testbed/sympy/utilities/tests/../../printing/x.py, line 9"
    assert "/testbed/sympy/printing/x.py" in engine._paths_in(flat)
    assert "/r/shop/prices.py" in engine._paths_in("newline: C:\\r\\tests\\..\\shop\\prices.py")
    new, old = tmp_path / "new", tmp_path / "old"
    for rel, data in {"new/shop/prices.py": b"x = 1\n\n", "old/shop/prices.py": b"x = 1\n", "new/shop/new.py": b"y\n"}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    eng = engine._Run.__new__(engine._Run)
    eng.root, eng.base_dir = new, old
    eng.changes = [gitdiff.ChangedFile("shop/prices.py", "shop/prices.py"), gitdiff.ChangedFile("shop/new.py", None)]
    assert eng._names_a_change("File ends with more than 1 newline: C:\\r\\tests\\..\\shop\\prices.py")
    assert eng._names_a_change("shop/new.py:1: W291 trailing whitespace")  # as your project writes it, a new file too
    assert not eng._names_a_change("File ends with more than 1 newline: /r/shop/_built.py")  # a file no change made
    assert not eng._names_a_change("prices.py ends with a blank line")  # which prices.py, it doesn't say
    # \r\n in the file on disk only, not in the commit's: a checkout that converts line ends made it, not the change
    (new / "shop/prices.py").write_bytes(b"x = 1\r\n\r\n")
    assert not eng._names_a_change("File contains carriage returns at end of line: /r/shop/prices.py, line 1")
    (old / "shop/prices.py").write_bytes(b"x = 1\r\n")  # the commit has them too: they are the file's own
    assert eng._names_a_change("File ends with more than 1 newline: /r/shop/prices.py")


def test_the_intent_names_a_value_only_as_a_whole_word():
    # Found on a real repository: "Add IMX500 Converter 3.19 test badges" was the change on input '3.19'.
    intent = Intent("Add IMX500 Converter 3.19 test badges.\nRefactor the 3.20 loader.")
    assert intent.names_value("3.19") == intent.names_value(3.19) == "3.19"
    assert intent.names_value("3.1") is None  # not a value inside 3.19
    assert intent.names_value("3.20") is None  # that sentence says the behaviour stays the same
    assert intent.names_value("a") is None and intent.names_value(True) is None


def test_numbers_and_quoted_values_in_the_intent_become_inputs():
    consts = Intent('Accept "EUR" too, and round to 2 places; 0.5 means half').constants()
    assert consts == {"int": [2], "float": [0.5], "str": ["EUR"]}


def test_intent_is_read_from_commits_and_from_the_pull_request(make_repo, tmp_path, monkeypatch):
    repo = make_repo({"a.py": "x = 1\n"})
    base = git(repo, "rev-parse", "HEAD").strip()
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "Make bulk_price round half up")
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"title": "Percent discounts", "body": "apply_discount takes 20"}}),
                     encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    intent = gather(repo, base, "also fix the totals")
    assert intent.sources == ["--intent", "commit messages", "pull request"]
    assert intent.mentions("bulk_price") and intent.mentions("apply_discount") and intent.mentions("total")
    assert 20 in intent.constants()["int"]


def test_release_notes_and_links_in_a_pull_request_are_not_intent(make_repo, tmp_path, monkeypatch):
    repo = make_repo({"a.py": "x = 1\n"})
    head = git(repo, "rev-parse", "HEAD").strip()
    body = ("Bumps checkout from 5 to 7. See [notes](https://example.com/v7.0.1)\n"
            "<details><summary>Release notes</summary><p>v7.0.0 fixes 1234 things in apply_discount</p></details>")
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"title": "Bump actions", "body": body}}), encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    intent = gather(repo, head)
    assert intent.mentions("apply_discount") is None
    assert intent.constants()["int"] == [5, 7]


def test_the_last_thing_the_person_typed_is_found_in_a_claude_code_transcript(tmp_path):
    transcript = tmp_path / "session.jsonl"
    lines = [
        {"type": "user", "message": {"role": "user", "content": "make bulk_price give 10% off from 10 items"}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Done."}]}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}},
        "not json at all",
    ]
    transcript.write_text("\n".join(json.dumps(x) if isinstance(x, dict) else x for x in lines), encoding="utf-8")
    assert last_prompt(str(transcript)) == "make bulk_price give 10% off from 10 items"
    assert last_prompt(str(tmp_path / "missing.jsonl")) == ""


def test_secret_looking_variables_never_reach_the_code_under_test():
    env, hidden = sandbox.scrub({"PATH": "/bin", "OPENAI_API_KEY": "sk-x", "GITHUB_TOKEN": "g", "AWS_REGION": "eu",
                                 "DATABASE_URL": "postgres://u:p@h/db", "GITHUB_ACTIONS": "true", "MY_SECRET": "s",
                                 "HOME": "/home/u"}, keep=["MY_SECRET"])
    assert hidden == ["AWS_REGION", "DATABASE_URL", "GITHUB_TOKEN", "OPENAI_API_KEY"]
    assert env == {"PATH": "/bin", "GITHUB_ACTIONS": "true", "MY_SECRET": "s", "HOME": "/home/u"}


def test_shrinking_moves_inputs_towards_a_typical_call_and_smaller_values():
    typical = [{"f": "2.5"}, {"v": 3}]
    rows = simpler.rows([{"f": "123.45"}, {"v": 9000}], typical)
    assert [{"f": "2.5"}, {"v": 9000}] in rows and [{"f": "123.45"}, {"v": 3}] in rows
    assert [{"f": "123.45"}, {"v": 0}] in rows
    assert simpler.rows([{"l": [{"v": 5}, {"v": 6}]}], typical)[:3] == [[{"f": "2.5"}], [{"l": []}], [{"l": [{"v": 5}]}]]
    assert simpler.rows([{"v": True}], [{"v": True}]) == [] and simpler.rows([{"v": True}], typical) == [[{"f": "2.5"}]]


def test_new_names_get_stand_ins_that_fail_when_called():
    stubs = engine._stubs({"average_order": "def", "Basket": "class", "fetch": "async def"})
    tree = ast.parse("def old():\n    return 1\n" + stubs)
    assert [n.name for n in tree.body] == ["old", "Basket", "average_order", "fetch"]
    assert "raise NotImplementedError('average_order is new in this change')" in stubs


def _finding(value: str) -> Finding:
    return Finding("changed", "shop.greet", "shop.py", 3, "Behaviour changed", "greet('@octocat')",
                   [("input", value), ("now", "returned '<b>x</b>'")], "returned 'a'", "returned 'b'",
                   {"file": "shop.py", "line": 4, "code": "return f'{name}!'"}, ".llmproof/findings/test_x.py",
                   "test_x", "def test_x():\n    assert greet('```') == 'a'\n",
                   "python -m pytest .llmproof/findings/test_x.py", "fails on your code (2 fresh runs)")


def test_markdown_puts_values_from_the_code_in_code_spans():
    result = Result(base="main (abc1234)", changed=["shop.greet"], findings=[_finding("greet('a|b @octocat')")])
    text = report.markdown(result)
    assert "| input | `greet('a\\|b @octocat')` |" in text  # a pipe cannot break the table
    assert "````python" in text  # the fence is longer than any backtick run in the test
    assert all("@octocat" in line and "`" in line for line in text.splitlines() if "@octocat" in line)


def test_verdicts_read_proven_held_and_stopped():
    assert report.summary(Result(stopped="not a git repository")) == "STOPPED: not a git repository"
    assert report.summary(Result(base="HEAD (abc1234)")).startswith("HELD: nothing to check")
    held = Result(base="HEAD (abc1234)", changed=["m.f"])
    held.stats.inputs, held.stats.mutants, held.stats.killed = 612, 23, 23
    assert report.summary(held).startswith("HELD: no proof of a bug. Tried 612 inputs and 23 planted bugs")
    assert held.verdict == "held"
    # Found on a real repository: HELD after running nothing read like a clean result.
    nothing = Result(base="HEAD (abc1234)", changed=["m.f"])
    assert report.summary(nothing) == ("HELD: llmproof could not run the changed function, so nothing was checked; "
                                       "the notes say why.")


def test_a_crash_on_a_key_the_input_never_held_is_set_aside():
    # Found on a real repository: shrinking took 'english' out of the input, and the KeyError stayed.
    crash = {"k": "raise", "x": ["builtins", "KeyError"], "msg": "'english'"}
    shrunk = [{"v": "hello"}, {"l": [{"d": []}, {"d": [[{"v": "hello"}, {"v": "hello"}]]}]}]
    assert engine._invented_key(crash, shrunk)
    assert not engine._invented_key(crash, [{"v": "english"}, {"l": [{"d": []}]}])  # the key may come from the input
    assert not engine._invented_key(crash, [{"v": "english"}])  # no dict at all: a table lookup keyed by the input


def test_a_test_run_that_will_not_start_is_explained_by_pytests_own_error_line():
    # Found on a real repository: the last line pytest printed was noise from the interpreter shutting down.
    output = ("ERROR tests/test_app.py - ModuleNotFoundError: No module named 'redis'\n"
              "!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!\n1 error in 0.52s\n"
              "Exception ignored in: <function Pool.__del__ at 0x7f>\nTypeError: 'NoneType' object is not callable\n")
    assert engine._why_pytest_stopped(output) == "ERROR tests/test_app.py - ModuleNotFoundError: No module named 'redis'"
    assert engine._why_pytest_stopped("E   ValueError: bad config\nlater output\n") == "ValueError: bad config"
    assert engine._why_pytest_stopped("") == "no details"
