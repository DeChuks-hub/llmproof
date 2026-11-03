import assert from "node:assert/strict";
import { test } from "node:test";
import { baseArgs, insidePath, statusText, summarize, trustLast } from "../findings";

const RESULT = {
  verdict: "proven",
  notes: ["hid 1 secret-looking environment variable"],
  findings: [
    {
      kind: "changed", title: "Behaviour changed", function: "shop.pricing.bulk_price", file: "shop/pricing.py", line: 13,
      input: "bulk_price(2.5, 10)", expected: "returned 22.5", actual: "returned 25.0",
      suspect: { file: "shop/pricing.py", line: 16, code: "if quantity > 10:" },
      test: { file: ".llmproof/findings/test_bulk_price_changed.py", name: "test_bulk_price_changed", command: "python -m pytest x" },
    },
    {
      kind: "untested", title: "No test covers this change", function: "shop.pricing.fee", file: "shop/pricing.py", line: 30,
      input: "fee(1)", expected: "returned 1", actual: "returned 2", suspect: null,
      test: { file: ".llmproof/findings/test_fee_covers_change.py" },
    },
  ],
};

test("each finding is shown at its suspect line: a bug as an error, a test gap as a warning", () => {
  const summary = summarize(JSON.stringify(RESULT));
  assert.equal(summary.verdict, "proven");
  assert.deepEqual(summary.marks.map((m) => [m.file, m.line, m.severity, m.kind]), [
    ["shop/pricing.py", 16, "error", "changed"],
    ["shop/pricing.py", 30, "warning", "untested"],
  ]);
  assert.equal(summary.marks[0].message,
    "Behaviour changed: bulk_price(2.5, 10) — expected returned 22.5; got returned 25.0. Proof: .llmproof/findings/test_bulk_price_changed.py");
  assert.equal(statusText(summary), "llmproof: PROVEN (2)");
});

test("a result is data: paths that leave the project are dropped, and odd values become plain text", () => {
  const forged = {
    verdict: ["not", "text"],
    findings: [
      { kind: "changed", title: "x", file: "../../etc/passwd", line: 1, test: { file: "a.py" } },
      { kind: "changed", title: "y", file: "C:\\Windows\\win.ini", line: 1 },
      { kind: "crash", title: "Crashes\non a valid input", file: "a.py", line: "7", input: { toString: 1 },
        test: { file: "/tmp/evil.py" } },
    ],
  };
  const summary = summarize(JSON.stringify(forged));
  assert.equal(summary.verdict, "unknown");
  assert.deepEqual(summary.marks.map((m) => [m.file, m.line, m.test]), [["a.py", 7, ""]]);
  assert.equal(summary.marks[0].message.includes("\n"), false);
  assert.equal(summarize("{not json").verdict, "unreadable");
  assert.equal(insidePath("src\\app.py"), "src/app.py");
  assert.equal(insidePath("a/../../b"), null);
});

test("a held result shows no problems", () => {
  const summary = summarize(JSON.stringify({ verdict: "held", findings: [] }));
  assert.deepEqual(summary.marks, []);
  assert.equal(statusText(summary), "llmproof: HELD");
});

test("a workspace's base is a revision, never an option", () => {
  assert.deepEqual(baseArgs("origin/main"), ["--base", "origin/main"]);
  assert.deepEqual(baseArgs(""), []);
  assert.deepEqual(baseArgs("--keep-env"), []); // a workspace setting can't sneak an option in
  assert.deepEqual(baseArgs("main --python x"), []);
  assert.deepEqual(baseArgs(42), []);
});

test("a last result git tracks is never shown: a repository could commit one with made-up findings", () => {
  assert.equal(trustLast(""), true);
  assert.equal(trustLast(".llmproof/last.json\n"), false);
  assert.equal(trustLast(null), false); // git couldn't say: nothing shows llmproof wrote it here
});
