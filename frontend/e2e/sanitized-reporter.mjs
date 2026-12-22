import { writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, dirname, relative, resolve, sep, join } from "node:path";

const SPEC_FILE = "e2e/authenticated.spec.mjs";
const SAFE_TITLES = new Set([
  "unauthenticated protected routes return to login",
  "authenticated dashboard, workspace, and empty history load",
  "analysis, history detail, and all persisted report downloads work",
  "CSRF and ownership boundaries reject unsafe or foreign requests",
  "expired sessions are rejected without changing session policy",
  "logout revokes the session and the old session cannot be reused",
]);
const SAFE_TEST_LINES = new Map([
  ["unauthenticated protected routes return to login", 114],
  ["authenticated dashboard, workspace, and empty history load", 127],
  ["analysis, history detail, and all persisted report downloads work", 153],
  ["CSRF and ownership boundaries reject unsafe or foreign requests", 227],
  ["expired sessions are rejected without changing session policy", 276],
  ["logout revokes the session and the old session cannot be reused", 289],
]);
const TARGET_TITLE = "authenticated dashboard, workspace, and empty history load";
const TARGET_FAILURE_LINES = new Map([
  [93, "SessionCookieSetupFailure"],
  [128, "SessionProvisioningFailure"],
  [129, "SessionCookieSetupFailure"],
  [131, "CsrfResponseWaitFailure"],
  [132, "CsrfResponseWaitFailure"],
  [134, "DashboardNavigationFailure"],
  [135, "CsrfResponseWaitFailure"],
  [136, "DashboardHeadingAssertionFailure"],
  [137, "WorkspaceLinkAssertionFailure"],
  [139, "HistoryNavigationFailure"],
  [140, "HistoryHeadingAssertionFailure"],
  [141, "EmptyHistoryAssertionFailure"],
  [143, "NewAnalysisNavigationFailure"],
  [144, "NewAnalysisHeadingAssertionFailure"],
  [145, "FilenameInputAssertionFailure"],
  [146, "SourceEditorAssertionFailure"],
  [147, "ReportAbsenceAssertionFailure"],
]);
const ALLOWED_STATUSES = new Set(["passed", "failed", "timedOut", "skipped", "interrupted"]);
const ALLOWED_RUN_STATUSES = new Set(["passed", "failed", "timedout", "interrupted", "unknown"]);
const MAX_REPORTED_RUN_ERRORS = 20;
const ALLOWED_CATEGORIES = new Set([
  "None",
  "TestTimeout",
  "SessionProvisioningFailure",
  "SessionCookieSetupFailure",
  "CsrfResponseWaitFailure",
  "DashboardNavigationFailure",
  "DashboardHeadingAssertionFailure",
  "WorkspaceLinkAssertionFailure",
  "HistoryNavigationFailure",
  "HistoryHeadingAssertionFailure",
  "EmptyHistoryAssertionFailure",
  "NewAnalysisNavigationFailure",
  "NewAnalysisHeadingAssertionFailure",
  "FilenameInputAssertionFailure",
  "SourceEditorAssertionFailure",
  "ReportAbsenceAssertionFailure",
  "TestAssertionFailure",
  "UnknownFailure",
]);

function safeStatusCodes(errors, annotations) {
  for (const annotation of annotations) {
    if (annotation?.type !== "prooftest-safe-csrf-statuses") continue;
    if (typeof annotation.description !== "string" || annotation.description.length > 256) continue;
    try {
      const actual = JSON.parse(annotation.description);
      if (
        Array.isArray(actual) &&
        actual.length > 0 &&
        actual.length <= 20 &&
        actual.every((status) => Number.isInteger(status) && status >= 100 && status <= 599)
      ) {
        return { expectedHttpStatus: 200, actualHttpStatuses: actual };
      }
    } catch {
      // Continue to the narrowly recognized assertion-message format below.
    }
  }
  for (const error of errors) {
    if (typeof error?.message !== "string" || error.message.length > 32_768) continue;
    const match = error.message.match(
      /expect\(received\)\.toContain\(expected\)(?:\s+\/\/ indexOf)? failed[\s\S]{0,4096}?Expected value:\s*(\d{3})\s*\r?\nReceived array:\s*\[([\d\s,]*)\]/,
    );
    if (!match) continue;
    const expected = Number(match[1]);
    const actual = match[2]
      .split(",")
      .map((value) => value.trim())
      .filter(Boolean)
      .map(Number);
    if (
      expected >= 100 &&
      expected <= 599 &&
      actual.length <= 20 &&
      actual.every((status) => status >= 100 && status <= 599)
    ) {
      return { expectedHttpStatus: expected, actualHttpStatuses: actual };
    }
  }
  return {};
}

export function safeTestSummary(test, result, cwd = process.cwd()) {
  if (!SAFE_TITLES.has(test?.title) || typeof test?.location?.file !== "string") return null;
  const relativeFile = relative(resolve(cwd), resolve(test.location.file)).split(sep).join("/");
  if (
    relativeFile !== SPEC_FILE ||
    !Number.isSafeInteger(test.location.line) ||
    test.location.line !== SAFE_TEST_LINES.get(test.title) ||
    !Number.isSafeInteger(test.location.column) ||
    test.location.column < 1 ||
    !ALLOWED_STATUSES.has(result?.status)
  ) {
    return null;
  }

  const errors = Array.isArray(result.errors) ? result.errors : [];
  const firstLocation = errors.find(
    (error) =>
      error?.location?.file &&
      relative(resolve(cwd), resolve(error.location.file)).split(sep).join("/") === SPEC_FILE &&
      Number.isSafeInteger(error.location.line) &&
      error.location.line > 0,
  )?.location;
  let category = "None";
  if (result.status === "timedOut") category = "TestTimeout";
  else if (result.status === "failed") {
    category =
      test.title === TARGET_TITLE && firstLocation
        ? TARGET_FAILURE_LINES.get(firstLocation.line) ?? "UnknownFailure"
        : "TestAssertionFailure";
  }

  const safe = {
    title: test.title,
    file: SPEC_FILE,
    line: test.location.line,
    column: test.location.column,
    status: result.status,
    category,
    failureLine: firstLocation?.line ?? null,
    ...safeStatusCodes(errors, Array.isArray(result.annotations) ? result.annotations : []),
  };
  return safe;
}

function diagnosticPath() {
  const runId = process.env.PROOFTEST_E2E_RUN_ID;
  const artifactDirectory = process.env.PROOFTEST_E2E_ARTIFACT_DIR;
  if (
    typeof runId !== "string" ||
    !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(runId) ||
    typeof artifactDirectory !== "string"
  ) {
    return null;
  }
  const target = resolve(artifactDirectory);
  const tempRoot = resolve(tmpdir());
  const expectedPrefix = `prooftest-playwright-${runId}-`;
  if (
    dirname(target).toLowerCase() !== tempRoot.toLowerCase() ||
    !basename(target).startsWith(expectedPrefix)
  ) {
    return null;
  }
  return join(target, "diagnostics.json");
}

export default class SanitizedReporter {
  #summaries = [];
  #errorCount = 0;

  printsToStdio() {
    return true;
  }

  onTestEnd(test, result) {
    const summary = safeTestSummary(test, result);
    if (summary) this.#summaries.push(summary);
  }

  onError() {
    this.#errorCount = Math.min(this.#errorCount + 1, MAX_REPORTED_RUN_ERRORS);
  }

  onEnd(result) {
    const outputPath = diagnosticPath();
    if (!outputPath) return;
    const runStatus = ALLOWED_RUN_STATUSES.has(result?.status) ? result.status : "unknown";
    try {
      writeFileSync(
        outputPath,
        JSON.stringify({
          version: 1,
          runStatus,
          runErrorCount: this.#errorCount,
          tests: this.#summaries,
        }),
        { encoding: "utf8", flag: "wx", mode: 0o600 },
      );
    } catch {
      // The runner reports a fixed unavailable diagnostic if the report cannot be written.
    }
  }
}
