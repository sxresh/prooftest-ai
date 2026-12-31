import { test } from "node:test";
import assert from "node:assert/strict";
import { generateCases, compareText } from "../src/lib/testPlan.ts";
test("boundaries are suggestions around the threshold", () => {
  assert.deepEqual(
    generateCases("Discount above 100", "").map((x) => x.input),
    ["99", "100", "101"],
  );
  assert.deepEqual(
    generateCases("", "if count >= 0:").map((x) => x.input),
    ["count = -1", "count = 0", "count = 1"],
  );
});
test("explicit input and output preserved", () => {
  assert.deepEqual(generateCases("120 => 110", "")[0], {
    input: "120",
    expected: "110",
    kind: "Example",
    requirement: "120 => 110",
  });
});
test("checks compare the edited draft without inferring runtime results", () => {
  const brief = "include: return 0;\nReject negative numbers";
  assert.equal(generateCases(brief, "")[0].input, "-1");
  assert.deepEqual(compareText(brief, "return 0", "return 0;"), [
    {
      requirement: "include: return 0;",
      original: "Text mismatch",
      draft: "Text check passed",
    },
  ]);
});
test("blank brief produces editable templates and literal checks stay separate", () => {
  assert.equal(generateCases("", "pass").length, 2);
  assert.equal(generateCases("exclude: eval(", "").length, 0);
});

test("a sentence-ending period preserves the threshold and decimals stay distinct", () => {
  assert.deepEqual(generateCases("Apply above 100.", "").map(c => c.input), ["99", "100", "101"]);
  assert.equal(generateCases("Apply above 100.5.", "")[0].kind, "Behavior");
});
