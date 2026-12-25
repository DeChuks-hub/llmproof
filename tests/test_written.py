"""What a function leaves in files is what it does.

Found on 25 December 2026: llmproof kept each file a call changes in a copy of its own, and looked at none of them. So a function that
saves the wrong total, writes the columns in another order, or writes over the lines it was to add to was "held": it returned the same.
What a file holds is compared now, JSON by its values and a table by its cells, and the proof reads the file back.
"""

from __future__ import annotations

import ast
import os
import sys

import pytest

from llmproof import engine, render, report
from llmproof import outcomes as oc
from llmproof.engine import Options, check

NOTHING = {"v": None}


def left(held: dict | None = None, result=NOTHING, **more) -> dict:
    return {"k": "ok", "r": result, **({"files": held} if held else {}), **more}


# --------------------------------------------------------- two calls compared


@pytest.mark.parametrize("name, one, other, alike", [
    ("a.txt", ["text", "one\n"], ["text", "one"], True),  # the end of the last line
    ("a.txt", ["text", "one\n"], ["text", "two\n"], False),
    ("a.txt", ["text", "total 0.30000000000000004"], ["text", "total 0.3"], True),
    ("a.txt", ["text", "a,b"], ["text", '"a","b"'], False),  # no table, for all its name says
    ("a.json", ["text", '{"a": 1, "b": [1, 2]}'], ["text", '{\n  "b": [1, 2],\n  "a": 1\n}\n'], True),
    ("a.json", ["text", '{"a": 1, "b": [1, 2]}'], ["text", '{"a": 1, "b": [2, 1]}'], False),
    ("a.json", ["text", '{"a": 1}'], ["text", '{"a": 1.5}'], False),
    ("a.json", ["text", "1"], ["text", "2"], False),
    ("a.json", ["text", '["\\u00e9"]'], ["text", '["é"]'], True),
    ("a.csv", ["text", "a,b\n1,2\n"], ["text", '"a","b"\n"1","2"\n'], True),
    ("a.csv", ["text", "a,b\n1,2\n"], ["text", "a,b\n2,1\n"], False),
    ("a.tsv", ["text", "a\tb\n"], ["text", '"a"\t"b"\n'], True),
    ("a.txt", ["text", "one"], None, False),
    ("a.txt", None, ["text", "one"], False),
    ("a.log", ["text", "one"], ["text", "two"], True),
    ("a.log.1", ["text", "one"], None, True),
    ("catalog", ["text", "one"], ["text", "two"], False),
    ("a.pkl", ["other"], ["other"], True),
    ("a.pkl", ["other"], None, False),
    ("a.pkl", ["other"], ["gone"], False),
    ("a.bin", ["bytes", "00"], ["bytes", "01"], False),
    ("a.bin", ["bytes", "00"], ["text", "x"], False),
    ("a.txt", ["gone"], ["gone"], True),
    ("a.txt", ["gone"], None, False),
    ("out", ["folder"], ["folder"], True),
    ("out", ["folder"], None, False),
    ("latest", ["link", "v1"], ["link", "v1"], True),
    ("latest", ["link", "v1"], ["link", "v2"], False),
    ("latest", ["link", "v1"], ["folder"], False),
])
def test_two_files_say_the_same(name, one, other, alike):
    a, b = (left({name: held} if held else None) for held in (one, other))
    assert (oc.files_apart(a, b) == []) is alike
    assert oc.same_outcome(a, b) is alike
    raised = [dict({k: v for k, v in o.items() if k != "r"}, k="raise", x=["builtins", "ValueError"]) for o in (a, b)]
    assert oc.same_outcome(*raised) is alike


def test_a_file_that_only_the_change_ever_writes_takes_nothing_away():
    saved, cached = {"out.txt": ["text", "one"]}, {"cache.txt": ["text", "two"]}
    assert oc.files_apart(left(saved), left({**saved, **cached})) == ["cache.txt"]
    assert oc.files_apart(left(saved), left({**saved, **cached}, adds=True)) == []
    assert oc.files_apart(left(saved), left(cached, adds=True)) == ["out.txt"]


# --------------------------------------------------------- in words, and as a test

COUNT, NONE = {"scores.json": ["text", '{"count": 2}']}, {"scores.json": ["text", '{"count": 0}']}


@pytest.mark.parametrize("one, other, before, now", [
    (left(COUNT), left(NONE), "wrote '{\"count\": 2}' to scores.json", "wrote '{\"count\": 0}' to scores.json"),
    (left(COUNT, {"v": 3}), left(NONE, {"v": 3}), "returned 3, and wrote '{\"count\": 2}' to scores.json", "returned 3, and wrote '{\"count\": 0}' to scores.json"),
    (left(COUNT), left(), "wrote '{\"count\": 2}' to scores.json", "wrote nothing to scores.json"),
    (left(), left(COUNT), "wrote nothing to scores.json", "wrote '{\"count\": 2}' to scores.json"),
    (left({"a.txt": ["gone"]}, stood=["a.txt"]), left(), "removed a.txt", "left a.txt alone"),
    (left(), left({"a.txt": ["text", "x"]}, stood=["a.txt"]), "left a.txt alone", "wrote 'x' to a.txt"),
    (left({"a.txt": ["gone"]}), left({"a.txt": ["text", ""]}), "removed a.txt", "wrote '' to a.txt"),
    (left({"out": ["folder"]}), left(), "made the folder out", "wrote nothing to out"),
    (left({"a.pkl": ["other"]}), left(), "wrote a.pkl", "wrote nothing to a.pkl"),
    (left({"latest": ["link", "v1"]}), left({"latest": ["link", "v2"]}), "made latest a link to v1", "made latest a link to v2"),
])
def test_what_each_version_wrote_is_said(one, other, before, now):
    assert engine._describe_pair(one, other) == (before, now)


def test_the_words_say_what_your_code_does_now():
    assert oc.present("wrote '1' to a.txt") == "writes '1' to a.txt" and oc.present("removed a.txt") == "removes a.txt"


META = {"module": "shop", "qualname": "save", "kind": "function", "params": [], "awaits": ""}


def lines_for(files: dict, result=NOTHING, folder: str = "") -> list[str]:
    imp = render.Imports()
    lines, _ = render.body(dict(META, folder=folder), [], left(result=result), imp, {"files": files})
    ast.parse("\n".join(lines))
    return lines


@pytest.mark.parametrize("files, checked", [
    (COUNT, ["assert json.loads(Path('scores.json').read_text(encoding=\"utf-8\")) == {'count': 2}"]),
    ({"a.txt": ["text", "one"]}, ["assert Path('a.txt').read_text(encoding=\"utf-8\") == 'one'"]),
    ({"a.txt": ["text", "one\ntwo\n"]}, ["assert Path('a.txt').read_text(encoding=\"utf-8\") == (", "    'one\\n'", "    'two\\n'", ")"]),
    ({"a.txt": ["text", "[1, NaN]"]}, ["assert Path('a.txt').read_text(encoding=\"utf-8\") == '[1, NaN]'"]),
    ({"a.txt": ["gone"], "out": ["folder"]}, ["assert not Path('a.txt').exists()", "assert Path('out').is_dir()"]),
    ({"a.bin": ["bytes", "00ff"], "a.pkl": ["other"]}, ["assert Path('a.bin').read_bytes() == b'\\x00\\xff'", "assert Path('a.pkl').exists()"]),
    ({"~/a.txt": ["text", "one"]}, ["assert Path('~/a.txt').expanduser().read_text(encoding=\"utf-8\") == 'one'"]),
    ({"runs/latest": ["link", "runs/v1"]}, ["assert Path('runs/latest').resolve() == Path('runs/v1').resolve()"]),
    ({"~/a": ["link", "~/b"]}, ["assert Path('~/a').expanduser().resolve() == Path('~/b').expanduser().resolve()"]),
])
def test_a_proof_reads_the_file_back(files, checked):
    assert lines_for(files) == ["save()", *checked]
    assert lines_for(files, {"v": 3}) == ["assert save() == 3", *checked]


def test_a_proof_that_a_file_is_left_alone_reads_it_before_the_call_too():
    """What your data file holds today is no part of the test: it may hold something else tomorrow."""
    alone = engine._arg_changes(left(), left({"a.txt": ["text", "x"], "b.txt": ["gone"], "c.txt": ["text", "y"]}, stood=["a.txt", "b.txt"]))
    assert alone == {"files": {"a.txt": ["as it was"], "b.txt": ["as it was"], "c.txt": ["gone"]}}
    assert lines_for(alone["files"]) == [
        "kept = Path('a.txt').read_bytes()", "kept_2 = Path('b.txt').read_bytes()", "save()", "assert Path('a.txt').read_bytes() == kept",
        "assert Path('b.txt').read_bytes() == kept_2", "assert not Path('c.txt').exists()"]


def test_a_file_is_checked_beside_an_object_that_no_test_can_write_whole():
    """An object is asserted at the places that differ, of which there are none here: that says nothing of the file."""
    order = {"o": ["shop", "Order", {"d": [[{"v": "log"}, {"r": "<Logger shop>"}]]}]}
    before, now = (dict(left({"a.txt": ["text", text]}), r=order) for text in ("x", "y"))
    assert engine._arg_changes(before, now)["files"] == {"a.txt": ["text", "x"]}


def test_an_argument_named_like_that_is_no_trouble():
    params = [{"name": "kept", "kind": "POSITIONAL_OR_KEYWORD", "default": None}]
    imp = render.Imports()
    lines, _ = render.body(dict(META, params=params), [{"l": []}], left(), imp, {"0": {"l": [{"v": 1}]}, "files": {"a.txt": ["as it was"]}})
    assert lines[0] == "kept = Path('a.txt').read_bytes()" and sum(line.startswith("kept = ") for line in lines) == 1, lines


def test_a_proof_that_runs_in_a_folder_of_yours_names_the_file_from_there():
    assert lines_for({"src/a.txt": ["gone"]}, folder="src") == ["save()", "assert not Path('a.txt').exists()"]
    assert lines_for({"src/a": ["link", "src/b"]}, folder="src") == ["save()", "assert Path('a').resolve() == Path('b').resolve()"]
    for files in ({"a.txt": ["gone"]}, {"src/a": ["link", "b"]}):
        with pytest.raises(render.NotRenderable):
            lines_for(files, folder="src")


@pytest.mark.parametrize("files", [{"a.txt": ["text", "x" * 2000]}, {"a.txt": None}])
def test_what_fills_pages_or_cannot_be_known_is_not_written(files):
    with pytest.raises(render.NotRenderable):
        lines_for(files)


# --------------------------------------------------------- whole checks

SAVE = '''import json
from typing import Dict


def save(scores: Dict[str, int], path: str = "scores.json") -> None:
    with open(path, "w", encoding="utf-8") as file:
        json.dump({"scores": scores, "count": len(scores)}, file)
'''
REPORT = '''from pathlib import Path
from typing import List


def report(prices: List[int]) -> int:
    lines = [f"{price}" for price in prices]
    lines.append(f"Total: {sum(prices)}")
    Path("report.txt").write_text("\\n".join(lines) + "\\n", encoding="utf-8")
    return len(prices)
'''
LOG = '''def note(name: str, value: int) -> None:
    with open("notes.csv", "a", encoding="utf-8") as file:
        file.write(f"{name},{value}\\n")
'''
CLEAN = '''import os


def clean(keep: bool) -> bool:
    if not keep and os.path.exists("cache.json"):
        os.remove("cache.json")
    return True
'''
PUBLISH = '''from pathlib import Path


def publish(text: str, dry_run: bool) -> bool:
    if not dry_run:
        Path("page.txt").write_text(text, encoding="utf-8")
    return True
'''
STOCK = '''import json


def add(name: str, count: int) -> int:
    with open("stock.json", encoding="utf-8") as file:
        stock = json.load(file)
    stock[name] = stock.get(name, 0) + count
    with open("stock.json", "w", encoding="utf-8") as file:
        json.dump(stock, file, indent=2)
    return stock[name]
'''


LATEST = '''import os
from pathlib import Path


def finish(run: int) -> None:
    Path(f"run-{run}").mkdir(exist_ok=True)
    if os.path.lexists("latest"):
        os.remove("latest")
    os.symlink(f"run-{run}", "latest", target_is_directory=True)
'''


def _check(make_repo, code: str, was: str, becomes: str, files: dict | None = None, changed: dict | None = None, **options):
    assert code.count(was) == 1, was
    repo = make_repo({"shop.py": code, **(files or {})}, {"shop.py": code.replace(was, becomes), **(changed or {})})
    return check(Options(path=str(repo), python=sys.executable, jobs=2, **{"mutants": False, **options}))


@pytest.mark.parametrize("code, was, becomes, files, before, now", [
    (SAVE, '"count": len(scores)', '"count": 0', {}, '"count": 1}\' to scores.json', '"count": 0}\' to scores.json'),
    (SAVE, '        json.dump({"scores": scores, "count": len(scores)}, file)\n', "        pass\n", {}, "wrote '{", "wrote '' to scores.json"),
    (REPORT, "sum(prices)}", "sum(prices[1:])}", {}, "and wrote '", "to report.txt"),
    (LOG, "{name},{value}", "{value},{name}", {}, "wrote '", "to notes.csv"),
    (LOG, '"a", encoding', '"w", encoding', {"notes.csv": "ada,1\n"}, "wrote 'ada,1\\n", "to notes.csv"),
    (CLEAN, '        os.remove("cache.json")\n', "        pass\n", {"cache.json": "{}\n"}, "returned True, and removed cache.json", "returned True, and left cache.json alone"),
    (CLEAN, "not keep and ", "", {"cache.json": "{}\n"}, "returned True, and left cache.json alone", "returned True, and removed cache.json"),
    (PUBLISH, "    if not dry_run:\n", "    if True:\n", {}, "returned True, and wrote nothing to page.txt", "to page.txt"),
    (STOCK, "stock[name] = stock.get(name, 0) + count", "stock = {name: stock.get(name, 0) + count}", {"stock.json": '{"pen": 3}\n'}, "and wrote '{", "to stock.json"),
])
def test_a_change_of_what_a_function_leaves_in_a_file_is_proven(make_repo, code, was, becomes, files, before, now):
    result = _check(make_repo, code, was, becomes, files)
    assert result.verdict == "proven", report.text(result)
    facts = dict(tuple(fact) for fact in result.findings[0].facts)
    assert before in facts["before"] and now in facts["now"], report.text(result)
    assert "Path(" in result.findings[0].test_source, result.findings[0].test_source


def test_a_link_that_leads_elsewhere_now_is_a_change(make_repo, tmp_path):
    try:
        os.symlink("nowhere", tmp_path / "a-link")
    except OSError:
        pytest.skip("this system lets no ordinary user make links")
    result = _check(make_repo, LATEST, 'os.symlink(f"run-{run}"', 'os.symlink(f"run-{run - 1}"')
    assert result.verdict == "proven", report.text(result)
    facts = dict(tuple(fact) for fact in result.findings[0].facts)
    assert facts["before"] == "made latest a link to run-3" and facts["now"] == "made latest a link to run-2", facts
    assert "assert Path('latest').resolve() == Path('run-3').resolve()" in result.findings[0].test_source


@pytest.mark.parametrize("code, was, becomes", [
    (SAVE, 'json.dump({"scores": scores, "count": len(scores)}, file)', 'file.write(json.dumps({"count": len(scores), "scores": scores}, indent=2) + "\\n")'),
    (REPORT, '    Path("report.txt").write_text("\\n".join(lines) + "\\n", encoding="utf-8")\n',
     '    with open("report.txt", "w", encoding="utf-8") as file:\n        for line in lines:\n            print(line, file=file)\n'),
])
def test_a_file_written_another_way_is_no_change(make_repo, code, was, becomes):
    result = _check(make_repo, code, was, becomes)
    assert result.verdict == "held" and result.stats.functions == 1, report.text(result)


def test_a_file_that_the_change_writes_besides_is_said_and_not_counted(make_repo):
    result = _check(make_repo, REPORT, "    return len(prices)\n", '    Path("report.count").write_text(str(len(prices)), encoding="utf-8")\n    return len(prices)\n')
    assert result.verdict == "held", report.text(result)
    assert any("also writes report.count" in note for note in result.notes), result.notes


def test_a_file_that_says_when_it_was_written_is_not_compared(make_repo):
    code = SAVE.replace("import json\n", "import json\nimport time\n").replace('"count": len(scores)', '"count": len(scores), "at": time.time()')
    result = _check(make_repo, code, '"scores": scores, ', '"scores": dict(scores), ')
    assert result.verdict == "held", report.text(result)
    assert any("what it writes to files differs from one call to the next" in note for note in result.notes), result.notes


def test_a_data_file_that_the_change_touches_too_makes_no_difference(make_repo):
    result = _check(make_repo, STOCK, "stock.get(name, 0) + count", "count + stock.get(name, 0)", {"stock.json": '{"pen": 3}\n'}, {"stock.json": '{"pen": 3, "ink": 5}\n'})
    assert result.verdict == "held", report.text(result)


def test_a_planted_bug_in_what_it_writes_that_your_tests_let_pass_is_shown(make_repo):
    tests = "import shop\n\n\ndef test_save(tmp_path):\n    shop.save({'a': 1}, str(tmp_path / 'scores.json'))\n"
    result = _check(make_repo, SAVE, '"count": len(scores)', '"count": len([*scores])', {"test_shop.py": tests}, mutants=True)
    shown = [finding for finding in result.findings if finding.kind in ("weak-tests", "untested")]
    assert shown and "Path(" in shown[0].test_source, report.text(result)
