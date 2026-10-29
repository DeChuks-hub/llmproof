"""Go support: values, literals and the module lookup, and one end-to-end check where Go is installed."""

from __future__ import annotations

import json
import os
import shutil
import sys

import pytest

from llmproof import goengine
from llmproof.engine import Options, check


def test_values_fit_their_types_and_unknown_types_are_left_alone():
    consts = {"ints": [9, 10, 11], "floats": [0.9], "strings": ["vip"]}
    assert goengine.candidates("uint8", consts)[:3] == ["1", "0", "2"]  # never -1, nor anything over 255
    assert all(0 <= int(v) <= 255 for v in goengine.candidates("byte", consts))
    assert {"9", "10", "11"} <= set(goengine.candidates("int", consts))  # the numbers the code compares against
    assert goengine.candidates("float64", consts)[0] == "2.5" and "0.9" in goengine.candidates("float64", consts)
    assert goengine.candidates("string", consts)[:2] == ['"hello"', '""'] and '"vip"' in goengine.candidates("string", consts)
    assert goengine.candidates("[]int", consts)[:2] == ["[]int{}", "[]int{0}"]
    assert goengine.candidates("map[string]bool", consts)[0] == "map[string]bool{}"
    for kind in ("Celsius", "*int", "[][]int", "map[int]string", "chan int", "func()", "error", "any"):
        assert goengine.candidates(kind, consts) is None, kind  # skipped with a note, never guessed


def test_go_literals_and_results_are_described_the_same_way_on_both_sides():
    assert goengine.go_string('say "hi"\né') == '"say \\"hi\\"\\n\\u00e9"'
    with pytest.raises(goengine.NotRenderable):
        goengine._float(float("inf"))
    expr = goengine.show(["int", "error"], ["r0", "r1"])
    assert expr.startswith('fmt.Sprintf("%#v", r0) + ", " + func() string {') and "strconv.Quote(r1.Error())" in expr
    assert goengine.same_outcome({"k": "ok", "r": "1"}, {"k": "ok", "r": "1"}) is True
    assert goengine.same_outcome({"k": "raise", "x": "runtime.boundsError"}, {"k": "ok", "r": "1"}) is False
    assert goengine.same_outcome({"k": "timeout"}, {"k": "ok", "r": "1"}) is None
    assert goengine.present(goengine.describe({"k": "ok", "r": "25"})) == "returns 25"


def test_a_file_belongs_to_the_module_whose_go_mod_is_above_it(tmp_path):
    (tmp_path / "svc" / "pricing").mkdir(parents=True)
    (tmp_path / "svc" / "go.mod").write_text("module example.com/svc\n\ngo 1.21\n", encoding="utf-8")
    assert goengine.module_dir(tmp_path, "svc/pricing/price.go") == ("svc", "example.com/svc")
    assert goengine.module_dir(tmp_path, "other/x.go") is None
    assert goengine.is_source("svc/pricing/price.go")
    assert not any(goengine.is_source(p) for p in ("svc/price_test.go", "vendor/x/y.go", "svc/testdata/z.go", "a.py"))


PRICING = ('package pricing\n\nimport "errors"\n\n// BulkPrice charges less for big orders.\n'
           "func BulkPrice(unit float64, quantity int) float64 {\n\tif quantity >= 10 {\n"
           "\t\treturn unit * float64(quantity) * 0.9\n\t}\n\treturn unit * float64(quantity)\n}\n\n"
           "func Average(xs []int) (int, error) {\n\tif len(xs) == 0 {\n\t\treturn 0, errors.New(\"empty\")\n\t}\n"
           "\ttotal := 0\n\tfor _, x := range xs {\n\t\ttotal += x\n\t}\n\treturn total / len(xs), nil\n}\n\n"
           "type Cart struct{ items []int }\n\nfunc (c *Cart) Add(x int) { c.items = append(c.items, x) }\n")


@pytest.mark.skipif(shutil.which("go") is None, reason="needs Go on PATH")
def test_a_go_regression_and_a_new_crash_are_each_proven_with_a_go_test(make_repo):
    new = PRICING.replace("quantity >= 10", "quantity > 10").replace(
        "func (c *Cart) Add(x int) { c.items = append(c.items, x) }",
        "func (c *Cart) Add(x int) { c.items = append(c.items, x*1) }") + \
        "\n// Ratio is new.\nfunc Ratio(part int, total int) int {\n\treturn part * 100 / total\n}\n"
    repo = make_repo({"go.mod": "module example.com/shop\n\ngo 1.21\n", "pricing/pricing.go": PRICING},
                     {"pricing/pricing.go": new})
    result = check(Options(path=str(repo), python=sys.executable, examples=40, jobs=1))
    found = {f.kind: f for f in result.findings}
    assert set(found) == {"changed", "crash"}, [(f.kind, f.call) for f in result.findings]
    assert found["changed"].call == "BulkPrice(2.5, 10)" and (found["changed"].expected, found["changed"].actual) == \
        ("returned 22.5", "returned 25")
    assert found["changed"].checked.startswith("fails on your code (2 fresh runs), passes on")
    assert found["crash"].call.startswith("Ratio(") and "divide by zero" in found["crash"].actual
    assert found["changed"].command.startswith("go test -overlay .llmproof/findings/go-overlay.json -run '^TestBulkPriceChanged$'")
    assert any("skipped pricing/pricing.go:*Cart.Add: methods are not supported yet" in n for n in result.notes)
    assert sorted(p.name for p in (repo / "pricing").iterdir()) == ["pricing.go"]  # the package itself is untouched
    overlay = json.loads((repo / ".llmproof" / "findings" / "go-overlay.json").read_text(encoding="utf-8"))
    assert len(overlay["Replace"]) == 2  # paths read from the module's folder: the file works wherever the project is
    assert not any(os.path.isabs(path) for pair in overlay["Replace"].items() for path in pair), overlay
