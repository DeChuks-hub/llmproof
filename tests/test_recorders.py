"""The two line recorders, called in this process without listening to any lines: the pytest plugin's (which test
ran each changed line) and the harness's (which lines of one file a call ran)."""

from __future__ import annotations

import importlib
import sys

from llmproof import _harness

sys.modules.setdefault("llmproof_harness", _harness)  # the name the plugin imports the harness by, in a check's run
from llmproof import _plugin  # noqa: E402

NAMES = ("recorded_calc", "recorded_copy")


def _alike(folder, monkeypatch):
    """The same function in two files. Python counts the two as equal (their code and first line are), whatever
    their files: the plugin's copy of a function and the original, or a module and a vendored copy of it."""
    for name in NAMES:
        (folder / f"{name}.py").write_text("def double(x):\n    return x + x\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(folder))
    try:
        return tuple(importlib.import_module(name).double.__code__ for name in NAMES)
    finally:
        for name in NAMES:
            sys.modules.pop(name, None)


def test_the_plugins_recorder_tells_a_function_from_its_copy_in_another_file(tmp_path, monkeypatch):
    # From llmproof's review of itself: the plugin's own copy of _guard_from_here ran first, so no test was recorded
    # running the original's lines, and a bug planted there was "untested" though a test ran it.
    mine, copy = _alike(tmp_path, monkeypatch)
    recorder = _plugin._LineRecorder({str(tmp_path / "recorded_calc.py"): [2]}, str(tmp_path))
    assert recorder._info(copy) is None  # not a changed file
    assert recorder._info(mine) == (_plugin._norm(str(tmp_path / "recorded_calc.py")), {2})


def test_the_harness_line_trace_tells_a_function_from_its_copy_in_another_file(tmp_path, monkeypatch):
    mine, copy = _alike(tmp_path, monkeypatch)
    trace = _harness.LineTrace(str(tmp_path / "recorded_calc.py"))
    assert trace._mine(copy) is False and trace._mine(mine) is True
