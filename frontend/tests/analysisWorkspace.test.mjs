import assert from "node:assert/strict";
import { test } from "node:test";
import { ApiRequestError } from "../src/lib/api.ts";
import {
  MAX_SOURCE_BYTES,
  MAX_SOURCE_LINES,
  analysisErrorMessage,
  validateAnalysisInput,
} from "../src/lib/analysisWorkspace.ts";

const validSource = "def add(a, b):\n    return a + b\n";

test("rejects empty and whitespace-only source", () => {
  assert.match(validateAnalysisInput("main.py", "").sourceError, /Add Python source/u);
  assert.match(validateAnalysisInput("main.py", " \n\t").sourceError, /Add Python source/u);
});

test("accepts safe relative Python filenames and normalizes backend-compatible slashes only for validation", () => {
  assert.equal(validateAnalysisInput("main.py", validSource).filenameError, null);
  assert.equal(validateAnalysisInput("src\\utils\\parse.py", validSource).filenameError, null);
});

test("rejects filenames and source containing malformed Unicode surrogates", () => {
  assert.notEqual(validateAnalysisInput(`bad\uD800.py`, validSource).filenameError, null);
  assert.match(validateAnalysisInput("main.py", `value = "\uD800"`).sourceError, /invalid Unicode/u);
  assert.match(validateAnalysisInput("main.py", `value = "\uDC00"`).sourceError, /invalid Unicode/u);
  assert.equal(validateAnalysisInput("main.py", "value = '🧪'").sourceError, null);
});

for (const filename of [
  "",
  "../main.py",
  "src/../main.py",
  "/tmp/main.py",
  "C:main.py",
  "C:/src/main.py",
  "src//main.py",
  "main.py.txt",
  "main.PY",
  `src/${"a".repeat(510)}.py`,
  `bad\u0000name.py`,
]) {
  test(`rejects unsafe Python filename ${JSON.stringify(filename)}`, () => {
    assert.notEqual(validateAnalysisInput(filename, validSource).filenameError, null);
  });
}

test("enforces the UTF-8 source byte limit", () => {
  const atLimit = "é".repeat(MAX_SOURCE_BYTES / 2);
  const overLimit = `${atLimit}é`;

  assert.equal(validateAnalysisInput("main.py", atLimit).sourceBytes, MAX_SOURCE_BYTES);
  assert.equal(validateAnalysisInput("main.py", atLimit).sourceError, null);
  assert.match(validateAnalysisInput("main.py", overLimit).sourceError, /256 KiB/u);
});

test("enforces the Python splitlines limit", () => {
  const atLimit = "line\n".repeat(MAX_SOURCE_LINES);
  const overLimit = "line\n".repeat(MAX_SOURCE_LINES + 1);

  assert.equal(validateAnalysisInput("main.py", atLimit).sourceLines, MAX_SOURCE_LINES);
  assert.equal(validateAnalysisInput("main.py", atLimit).sourceError, null);
  assert.equal(validateAnalysisInput("main.py", overLimit).sourceLines, MAX_SOURCE_LINES + 1);
  assert.match(validateAnalysisInput("main.py", overLimit).sourceError, /10,000-line/u);
});

test("counts Python line separators and code points", () => {
  const metrics = validateAnalysisInput("main.py", "é\u2028line\r\nlast\n");
  assert.equal(metrics.characterCount, 13);
  assert.equal(metrics.sourceLines, 3);
});

const errorCases = [
  [400, "invalid_request", "could not be validated"],
  [401, "unauthenticated", "Your session has expired."],
  [403, "origin_not_allowed", "allowed app origin"],
  [403, "csrf_invalid", "security token needs to be refreshed"],
  [409, "analysis_already_active", "already in progress"],
  [413, "request_too_large", "request is too large"],
  [422, "invalid_input", "could not be validated"],
  [429, "rate_limit_exceeded", "limit has been reached"],
  [503, "analysis_unavailable", "temporarily unavailable"],
];

for (const [status, code, expectedMessage] of errorCases) {
  test(`maps analysis API error ${status} ${code} to a safe message`, () => {
    const error = new ApiRequestError("backend detail", status, code);
    assert.match(analysisErrorMessage(error), new RegExp(expectedMessage, "u"));
    assert.doesNotMatch(analysisErrorMessage(error), /backend detail/u);
  });
}

test("uses a safe fallback for unexpected errors", () => {
  assert.equal(
    analysisErrorMessage(new Error("source code should not appear here")),
    "We couldn't complete the analysis. Please try again.",
  );
});

test("does not expose an unexpected API error message", () => {
  assert.equal(
    analysisErrorMessage(new ApiRequestError("internal database exception", 500, "internal_error")),
    "We couldn't complete the analysis. Please try again.",
  );
});
