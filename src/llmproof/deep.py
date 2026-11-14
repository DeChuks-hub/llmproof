"""``--deep``: CrossHair searches for the inputs that reach each path of a changed function.

Random and edge-case inputs miss the input a branch like ``if n * 7 + 3 == 700003`` waits for.
CrossHair (https://github.com/pschanely/CrossHair) runs the function symbolically and asks an SMT
solver for inputs that reach every path. llmproof adds those inputs to the front of the function's
plan, so its usual pipeline judges them: run on your code and the old code, compared, shrunk and
written down as a test. CrossHair only proposes; the verdict comes from running the code.

CrossHair runs in the Python that runs your tests, in a process of its own with a time limit and an
empty folder, and it blocks side effects (files, sockets, subprocesses) while it explores.
"""

from __future__ import annotations

import ast
from pathlib import Path

from . import sandbox
from .seeds import recipe

PER_CONDITION = 4.0  # seconds the solver may spend on one branch condition
LIMIT = 45.0  # seconds for one function, at most


def available(python: str, env: dict, cwd: Path) -> bool:
    """Whether CrossHair runs in the Python that runs your tests: its command line answers --help."""
    run = sandbox.run([python, "-m", "crosshair", "--help"], cwd, env, 60)
    return run.code == 0


def inputs(python: str, target: str, env: dict, cwd: Path, limit: float = LIMIT) -> list[dict]:
    """Seeds ({"args": [], "kwargs": {...}}) for ``target`` (module.qualname), one per path CrossHair
    covered, keeping only arguments llmproof can write down as literals."""
    run = sandbox.run([python, "-m", "crosshair", "cover", target, "--example_output_format", "arg_dictionary",
                       "--coverage_type", "path", "--per_condition_timeout", str(PER_CONDITION),
                       "--per_path_timeout", str(PER_CONDITION)], cwd, env, limit)
    seeds = []
    for line in run.output.splitlines():
        line = line.strip()
        if not (line.startswith("{") and line.endswith("}")):
            continue
        try:
            found = ast.literal_eval(line)
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            continue  # an argument CrossHair could only show as an object, not a literal
        if not isinstance(found, dict) or not all(isinstance(k, str) for k in found):
            continue
        kwargs = {name: recipe(value) for name, value in found.items()}
        if all(r is not None for r in kwargs.values()):
            seed = {"args": [], "kwargs": kwargs}
            if seed not in seeds:
                seeds.append(seed)
    return seeds
