import assert from "node:assert/strict";
import { test } from "node:test";
import {
  analysisTimestamps,
  countFindings,
  findingsPresentationState,
  filterFindings,
  hasAnalysisResponse,
  isSyntaxFinding,
  ruffStatusLabel,
  shouldShowTruncationWarning,
} from "../src/lib/analysisResults.ts";

function finding(overrides = {}) {
  return {
    finding_id: "fd_test",
    category: "static_analysis",
    rule_id: "AST100",
    origin: "python_ast",
    title: "Example finding",
    message: "A returned analysis message.",
    severity: "info",
    file_path: "src/main.py",
    line_start: 4,
    line_end: 4,
    column_start: 2,
    source_location: "src/main.py:4:2",
    ...overrides,
  };
}

const findings = [
  finding({ finding_id: "fd_error", rule_id: "PY-SYNTAX", severity: "error", title: "Invalid syntax" }),
  finding({ finding_id: "fd_warning", origin: "ruff", severity: "warning" }),
  finding({ finding_id: "fd_info", severity: "info" }),
];

test("derives all severity counts from the returned findings", () => {
  assert.deepEqual(countFindings(findings), { all: 3, error: 1, warning: 1, info: 1 });
  assert.deepEqual(countFindings([]), { all: 0, error: 0, warning: 0, info: 0 });
});

test("selects a clean empty state without creating placeholder findings", () => {
  assert.equal(findingsPresentationState(countFindings([]).all, 0), "clean");
});

test("selects an empty-filter state only when other severities exist", () => {
  assert.equal(findingsPresentationState(3, 0), "filtered_empty");
  assert.equal(findingsPresentationState(3, 1), "list");
});

test("marks results unavailable when the in-memory response is absent", () => {
  assert.equal(hasAnalysisResponse(null), false);
  assert.equal(hasAnalysisResponse({ findings: [] }), true);
});

test("shows the incomplete-results warning only when the response is truncated", () => {
  assert.equal(shouldShowTruncationWarning(true), true);
  assert.equal(shouldShowTruncationWarning(false), false);
});

test("filters the findings by each supported severity and all", () => {
  assert.deepEqual(filterFindings(findings, "all"), findings);
  assert.deepEqual(filterFindings(findings, "error"), [findings[0]]);
  assert.deepEqual(filterFindings(findings, "warning"), [findings[1]]);
  assert.deepEqual(filterFindings(findings, "info"), [findings[2]]);
});

test("identifies a returned PY-SYNTAX finding without changing its message or location", () => {
  const syntaxFinding = findings[0];
  assert.equal(isSyntaxFinding(syntaxFinding), true);
  assert.equal(syntaxFinding.message, "A returned analysis message.");
  assert.equal(syntaxFinding.source_location, "src/main.py:4:2");
  assert.equal(syntaxFinding.line_start, 4);
  assert.equal(syntaxFinding.column_start, 2);
  assert.equal(isSyntaxFinding(findings[1]), false);
});

test("labels actual Ruff statuses, including skipped syntax analysis", () => {
  assert.equal(ruffStatusLabel("completed"), "Completed");
  assert.equal(ruffStatusLabel("skipped_empty"), "Skipped · empty source");
  assert.equal(ruffStatusLabel("skipped_syntax_error"), "Skipped · syntax error");
  assert.equal(ruffStatusLabel("unavailable"), "Unavailable");
  assert.equal(ruffStatusLabel("timed_out"), "Timed out");
  assert.equal(ruffStatusLabel("failed"), "Failed");
});

test("uses the created and completed timestamps returned by the backend", () => {
  const response = {
    created_at: "2026-11-14T10:00:00Z",
    completed_at: "2026-11-14T10:00:01Z",
  };
  assert.deepEqual(analysisTimestamps(response), [
    ["Created", response.created_at],
    ["Completed", response.completed_at],
  ]);
});
