import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { test } from "node:test";
import { join, resolve } from "node:path";
import { tmpdir } from "node:os";
import SanitizedReporter, { safeTestSummary } from "../e2e/sanitized-reporter.mjs";

const title = "authenticated dashboard, workspace, and empty history load";
const spec = resolve("e2e/authenticated.spec.mjs");

function testCase(overrides = {}) {
  return {
    title,
    location: { file: spec, line: 127, column: 1 },
    ...overrides,
  };
}

function writeReporterReport(status, errorEvents = 0) {
  const runId = "9f41bc63-1d8f-46e8-a176-5ba5e3d65011";
  const artifactRoot = mkdtempSync(join(tmpdir(), `prooftest-playwright-${runId}-`));
  const previousRunId = process.env.PROOFTEST_E2E_RUN_ID;
  const previousArtifactDir = process.env.PROOFTEST_E2E_ARTIFACT_DIR;
  process.env.PROOFTEST_E2E_RUN_ID = runId;
  process.env.PROOFTEST_E2E_ARTIFACT_DIR = artifactRoot;
  try {
    const reporter = new SanitizedReporter();
    for (let index = 0; index < errorEvents; index += 1) {
      reporter.onError({ message: "private error", stack: "private stack" });
    }
    reporter.onTestEnd(testCase(), { status: "passed", errors: [] });
    reporter.onEnd({ status, message: "private overall error" });
    return JSON.parse(readFileSync(join(artifactRoot, "diagnostics.json"), "utf8"));
  } finally {
    if (previousRunId === undefined) delete process.env.PROOFTEST_E2E_RUN_ID;
    else process.env.PROOFTEST_E2E_RUN_ID = previousRunId;
    if (previousArtifactDir === undefined) delete process.env.PROOFTEST_E2E_ARTIFACT_DIR;
    else process.env.PROOFTEST_E2E_ARTIFACT_DIR = previousArtifactDir;
    rmSync(artifactRoot, { recursive: true, force: true });
  }
}

test("structured reporter associates the exact allowlisted title and test location", () => {
  const summary = safeTestSummary(testCase(), {
    status: "failed",
    errors: [{ location: { file: spec, line: 141, column: 3 }, message: "private assertion text" }],
  });

  assert.deepEqual(summary, {
    title,
    file: "e2e/authenticated.spec.mjs",
    line: 127,
    column: 1,
    status: "failed",
    category: "EmptyHistoryAssertionFailure",
    failureLine: 141,
  });
});

test("structured reporter classifies the cookie setup helper failure", () => {
  const summary = safeTestSummary(testCase(), {
    status: "failed",
    errors: [{ location: { file: spec, line: 93, column: 3 }, message: "not retained" }],
  });

  assert.equal(summary.category, "SessionCookieSetupFailure");
  assert.equal(summary.failureLine, 93);
});

test("structured reporter extracts only numeric HTTP statuses from a known matcher shape", () => {
  const summary = safeTestSummary(testCase(), {
    status: "failed",
    errors: [
      {
        location: { file: spec, line: 141, column: 3 },
        message:
          "Error: expect(received).toContain(expected) // indexOf failed\n" +
          "Expected value: 200\nReceived array: [503] token=private",
      },
    ],
  });

  assert.equal(summary.expectedHttpStatus, 200);
  assert.deepEqual(summary.actualHttpStatuses, [503]);
  assert.equal(JSON.stringify(summary).includes("private"), false);
});

test("structured reporter extracts only the fixture's allowlisted CSRF status annotation", () => {
  const summary = safeTestSummary(testCase(), {
    status: "failed",
    errors: [{ location: { file: spec, line: 135, column: 3 }, message: "private failure detail" }],
    annotations: [
      { type: "other", description: "token=private" },
      { type: "prooftest-safe-csrf-statuses", description: "[403]" },
    ],
  });

  assert.equal(summary.category, "CsrfResponseWaitFailure");
  assert.equal(summary.expectedHttpStatus, 200);
  assert.deepEqual(summary.actualHttpStatuses, [403]);
  assert.equal(JSON.stringify(summary).includes("private"), false);
});

test("structured reporter rejects title or location mismatches", () => {
  assert.equal(safeTestSummary(testCase({ title: "untrusted title" }), { status: "failed" }), null);
  assert.equal(
    safeTestSummary(
      testCase({ location: { file: spec, line: 128, column: 1 } }),
      { status: "failed" },
    ),
    null,
  );
  assert.equal(
    safeTestSummary(
      testCase({ location: { file: resolve("e2e/other.spec.mjs"), line: 127, column: 1 } }),
      { status: "failed" },
    ),
    null,
  );
});

test("structured reporter accepts the four current test declaration locations only", () => {
  const cases = [
    ["analysis, history detail, and all persisted report downloads work", 153],
    ["CSRF and ownership boundaries reject unsafe or foreign requests", 227],
    ["expired sessions are rejected without changing session policy", 276],
    ["logout revokes the session and the old session cannot be reused", 289],
  ];
  for (const [title, line] of cases) {
    assert.notEqual(
      safeTestSummary({ title, location: { file: spec, line, column: 1 } }, { status: "passed" }),
      null,
    );
  }
  for (const [title, line] of cases.map(([name, currentLine]) => [name, currentLine - 3])) {
    assert.equal(
      safeTestSummary({ title, location: { file: spec, line, column: 1 } }, { status: "passed" }),
      null,
    );
  }
});

test("structured reporter records overall status, passed tests, and bounded error count only", () => {
  const secret = "cookie=private token=secret source=untrusted";
  const report = writeReporterReport("failed", 35);
  const serialized = JSON.stringify(report);

  assert.equal(report.runStatus, "failed");
  assert.equal(report.runErrorCount, 20);
  assert.equal(report.tests.length, 1);
  assert.equal(report.tests[0].status, "passed");
  assert.equal(serialized.includes(secret), false);
  assert.equal(serialized.includes("private"), false);
  assert.equal(serialized.includes("stack"), false);
});

test("structured reporter records a passing overall status", () => {
  const report = writeReporterReport("passed");

  assert.equal(report.runStatus, "passed");
  assert.equal(report.runErrorCount, 0);
  assert.equal(report.tests[0].status, "passed");
});

test("structured reporter classifies unknown failures without retaining error text", () => {
  const secret = "cookie=private token=secret source=untrusted";
  const summary = safeTestSummary(testCase(), {
    status: "failed",
    errors: [{ location: { file: spec, line: 148, column: 1 }, message: secret }],
  });

  assert.equal(summary.category, "UnknownFailure");
  assert.equal(JSON.stringify(summary).includes(secret), false);
});

test("structured reporter records pass status and timeout category", () => {
  assert.equal(safeTestSummary(testCase(), { status: "passed", errors: [] }).category, "None");
  assert.equal(safeTestSummary(testCase(), { status: "timedOut", errors: [] }).category, "TestTimeout");
});
