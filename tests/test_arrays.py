"""NumPy arrays and numbers as llmproof records, builds and makes them. Skipped where NumPy isn't installed: CI's
Linux jobs install it."""

from __future__ import annotations

import sys

import pytest

from llmproof import _harness as h
from llmproof.engine import Options, check

np = pytest.importorskip("numpy")


def test_an_array_is_recorded_by_what_it_holds():
    grid = np.arange(4, dtype=np.int64).reshape(2, 2)
    assert h.canon(grid) == {"nd": ["int64", [2, 2], {"l": [{"l": [{"v": 0}, {"v": 1}]}, {"l": [{"v": 2}, {"v": 3}]}]}]}
    # its text showed a long array's ends only, rounded to 8 digits: a value changed in the middle went unseen
    flat, nudged = np.zeros(2000), np.zeros(2000)
    nudged[1000] = 1e-9
    assert h.canon(flat)["ndh"][:2] == ["float64", [2000]] and h.canon(flat) != h.canon(nudged)
    assert h.canon(np.array([1 + 2j]))["ndh"][0] == "complex128"  # no way to write it out, but compared all the same
    assert h.canon(np.array([None], dtype=object)) == {"nd": ["object", [1], {"l": [{"v": None}]}]}
    assert h.canon(np.array([object()] * 2000, dtype=object)) == {"trunc": "ndarray"}
    for made in (grid, np.zeros((0, 3)), np.array(5), np.array(["a", "bc"]), np.array([b"x"]), np.array([True, False]),
                 np.array([1.5, np.nan], dtype=np.float32)):
        again = h.build(h.canon(made))
        assert again.dtype == made.dtype and again.shape == made.shape, made
        assert np.array_equal(again, made, equal_nan=made.dtype.kind == "f"), made
    assert h.to_recipe(grid) == h.canon(grid) and h.to_recipe(flat) is None  # a digest can't be built back
    masked = np.ma.masked_array([1, 2], mask=[False, True])
    assert "nd" not in h.canon(masked)  # a subclass of ndarray: recorded as before


def test_a_numpy_number_keeps_its_type():
    assert h.canon(np.int64(3)) == {"ng": ["int64", {"v": 3}]} and type(h.build(h.canon(np.int64(3)))) is np.int64
    assert h.canon(np.bool_(True)) == {"ng": ["bool", {"v": True}]} and h.build(h.canon(np.bool_(True))) is np.True_
    assert h.canon(np.float32(0.5)) == {"ng": ["float32", {"f": "0.5"}]}
    assert h.canon(np.float64(0.5)) == {"f": "0.5"}  # a float, as it was
    assert "r" in h.canon(np.datetime64("2024-01-01"))


def test_a_parameter_typed_as_an_array_is_given_arrays_of_its_dtype():
    import numpy.typing as npt

    assert h.describe(np.ndarray) == (("ndarray", "float64", "f"), False)  # no dtype named: floats, a guess
    assert h.describe(npt.NDArray[np.int32]) == (("ndarray", "int32", "i"), True)
    assert h.describe(npt.NDArray[np.bool_]) == (("ndarray", "bool", "b"), True)
    assert h.describe(npt.NDArray[np.floating]) == (("ndarray", "float64", "f"), True)  # abstract: one of its kind
    assert h.describe(npt.NDArray[np.integer]) == (("ndarray", "int64", "i"), True)
    assert h.describe(npt.NDArray[np.str_]) == (None, False)  # text: arrays llmproof doesn't make
    gen = h.Gen(2)
    for spec in (("ndarray", "float64", "f"), ("ndarray", "int8", "i"), ("ndarray", "uint8", "u"),
                 ("ndarray", "bool", "b")):
        for recipe in [gen.typical(spec), *gen.edges(spec), *(gen.rand(spec) for _ in range(30))]:
            value = h.build(recipe)
            assert isinstance(value, np.ndarray) and str(value.dtype) == spec[1], recipe
    assert h.build(gen.typical(("ndarray", "float64", "f"))).tolist() == [1.0, 2.0, 3.0]
    param = h._params_of(_takes_an_array, skip_first=False)[0][0]
    assert h._fits(gen.typical(param.spec), param) and not h._fits({"v": 3}, param)


def _takes_an_array(values: np.ndarray) -> float:
    return float(values.sum())


ARRAYS = """import numpy as np


def scale(values: np.ndarray, factor: float) -> np.ndarray:
    return values * factor
"""


def test_a_function_on_arrays_is_proven_with_numpy_s_own_comparison(make_repo):
    # an array parameter was "cannot make values", and an array result was compared by its text
    repo = make_repo({"arrays.py": ARRAYS}, {"arrays.py": ARRAYS.replace("values * factor", "np.abs(values) * factor")})
    result = check(Options(path=str(repo), python=sys.executable, examples=30, jobs=1, mutants=False))
    found = {f.kind: f for f in result.findings}
    assert "changed" in found, ([(f.kind, f.call) for f in result.findings], result.notes)
    source = found["changed"].test_source
    assert "numpy.array(" in source and "numpy.testing.assert_array_equal" in source, source


INPLACE = """import numpy as np


def halve(values: np.ndarray) -> None:
    values /= 2
"""


def test_an_array_changed_in_place_is_compared_by_what_it_holds_after(make_repo):
    # an array has no __dict__, so a function that changes one in place was never seen to change it
    assert h._mutable(np.zeros(2)) and not h._mutable(np.float32(1.0))
    repo = make_repo({"inplace.py": INPLACE}, {"inplace.py": INPLACE.replace("values /= 2", "values /= 3")})
    result = check(Options(path=str(repo), python=sys.executable, examples=20, jobs=1, mutants=False))
    found = {f.kind: f for f in result.findings}
    assert "changed" in found, ([(f.kind, f.call) for f in result.findings], result.notes)
    assert "numpy.testing.assert_array_equal(values" in found["changed"].test_source, found["changed"].test_source
