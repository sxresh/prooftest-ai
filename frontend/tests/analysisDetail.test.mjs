import assert from "node:assert/strict";
import { test } from "node:test";
import { ApiRequestError } from "../src/lib/api.ts";
import {
  analysisDetailErrorMessage,
  isValidAnalysisId,
  loadAnalysisDetail,
} from "../src/lib/analysisDetail.ts";
import { isSyntaxFinding, shouldShowTruncationWarning } from "../src/lib/analysisResults.ts";

const validId = "an_00000000-0000-0000-0000-000000000001";
const report = {
  request_id: "req_1",
  analysis_id: validId,
  status: "completed",
  created_at: "2026-11-14T10:00:00Z",
  completed_at: "2026-11-14T10:00:01Z",
  filename: "src/main.py",
  ruff_status: "skipped_syntax_error",
  ruff_message: "Ruff was skipped.",
  findings_truncated: true,
  findings: [{
    finding_id: "fd_1", category: "static_analysis", rule_id: "PY-SYNTAX", origin: "python_ast",
    title: "Syntax error", message: "Invalid syntax", severity: "error", file_path: "src/main.py",
    line_start: 4, line_end: 4, column_start: 3, source_location: "src/main.py:4:3",
  }],
  suggestions: [{ suggestion_id: "sg_1", text: "Review this expression.", advisory: true, model_identifier: "gemini-test" }],
  ai_assistance: { status: "completed", code: null },
};

test("accepts the backend public analysis ID format", () => {
  assert.equal(isValidAnalysisId(validId), true);
  assert.equal(isValidAnalysisId("an_00000000-0000-0000-0000-00000000000A"), true);
});

test("rejects malformed IDs before calling the API", async () => {
  let calls = 0;
  const result = await loadAnalysisDetail("../../not-an-id", async () => { calls += 1; return report; });
  assert.deepEqual(result, { status: "invalid_id" });
  assert.equal(calls, 0);
});

test("loads and retains the full response including findings, suggestions and syntax details", async () => {
  let receivedId;
  const result = await loadAnalysisDetail(validId, async (id) => { receivedId = id; return report; });
  assert.equal(receivedId, validId);
  assert.deepEqual(result, { status: "loaded", response: report });
  if (result.status !== "loaded") assert.fail("expected loaded response");
  assert.equal(result.response.findings[0].source_location, "src/main.py:4:3");
  assert.equal(isSyntaxFinding(result.response.findings[0]), true);
  assert.equal(result.response.suggestions[0].text, "Review this expression.");
  assert.equal(shouldShowTruncationWarning(result.response.findings_truncated), true);
  assert.equal(result.response.ai_assistance.code, null);
});

test("a fresh detail load retrieves again, supporting refresh without browser storage", async () => {
  let calls = 0;
  const load = async () => { calls += 1; return report; };
  await loadAnalysisDetail(validId, load);
  await loadAnalysisDetail(validId, load);
  assert.equal(calls, 2);
});

test("maps 404 to an unavailable record state without revealing ownership", async () => {
  const result = await loadAnalysisDetail(validId, async () => { throw new ApiRequestError("raw detail", 404, "analysis_not_found"); });
  assert.deepEqual(result, { status: "not_found" });
  assert.match(analysisDetailErrorMessage("not_found"), /expired, been deleted, or belong to another account/u);
  assert.doesNotMatch(analysisDetailErrorMessage("not_found"), /raw detail/u);
});

test("maps expired sessions to the existing authentication flow state", async () => {
  const result = await loadAnalysisDetail(validId, async () => { throw new ApiRequestError("unauthenticated", 401, "unauthenticated"); });
  assert.deepEqual(result, { status: "unauthenticated" });
  assert.match(analysisDetailErrorMessage("unauthenticated"), /session has expired/u);
});

test("maps service unavailable and unexpected errors to safe messages", async () => {
  const unavailable = await loadAnalysisDetail(validId, async () => { throw new ApiRequestError("internal", 503, "analysis_unavailable"); });
  const unexpected = await loadAnalysisDetail(validId, async () => { throw new Error("database internals"); });
  assert.deepEqual(unavailable, { status: "unavailable" });
  assert.match(analysisDetailErrorMessage("unavailable"), /temporarily unavailable/u);
  assert.deepEqual(unexpected, { status: "error" });
  assert.equal(analysisDetailErrorMessage("error"), "We couldn't load this analysis. Please try again.");
});

test("returns an actual clean report without fabricating findings", async () => {
  const cleanReport = { ...report, findings: [], findings_truncated: false, suggestions: [] };
  const result = await loadAnalysisDetail(validId, async () => cleanReport);
  assert.equal(result.status, "loaded");
  if (result.status === "loaded") {
    assert.deepEqual(result.response.findings, []);
    assert.deepEqual(result.response.suggestions, []);
    assert.equal(shouldShowTruncationWarning(result.response.findings_truncated), false);
  }
});
