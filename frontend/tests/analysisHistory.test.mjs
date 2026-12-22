import assert from "node:assert/strict";
import { test } from "node:test";
import { ApiRequestError } from "../src/lib/api.ts";
import {
  analysisHistoryReducer,
  canDeleteAnalysis,
  canLoadMore,
  createAnalysisHistoryState,
  historyDateLabel,
  historyDeleteConfirmation,
  historyErrorMessage,
  historyItemDisplay,
  isAnalysisMissingError,
  isExpiredSessionError,
} from "../src/lib/analysisHistory.ts";

function item(overrides = {}) {
  return {
    analysis_id: "an_01",
    status: "completed",
    filename: "src/main.py",
    created_at: "2026-11-14T10:00:00Z",
    completed_at: "2026-11-14T10:00:02Z",
    finding_count: 3,
    suggestion_count: 1,
    ruff_status: "completed",
    findings_truncated: false,
    ai_status: "not_requested",
    ...overrides,
  };
}

function response(items, next_cursor = null) {
  return { items, next_cursor };
}

test("starts in an initial loading state and accepts the first history page", () => {
  const initial = createAnalysisHistoryState();
  assert.equal(initial.status, "loading");
  const state = analysisHistoryReducer(initial, { type: "load_succeeded", response: response([item()], "opaque-next") });
  assert.equal(state.status, "ready");
  assert.equal(state.items[0].analysis_id, "an_01");
  assert.equal(state.nextCursor, "opaque-next");
});

test("represents empty history without fabricating records", () => {
  const state = analysisHistoryReducer(createAnalysisHistoryState(), { type: "load_succeeded", response: response([]) });
  assert.equal(state.status, "ready");
  assert.deepEqual(state.items, []);
  assert.equal(state.nextCursor, null);
  assert.equal(canLoadMore(state), false);
});

test("maps exact history metadata for display", () => {
  assert.deepEqual(historyItemDisplay(item({ findings_truncated: true, ai_status: "completed" })), {
    filename: "src/main.py",
    createdAt: "2026-11-14T10:00:00Z",
    completedAt: "2026-11-14T10:00:02Z",
    findingCount: 3,
    suggestionCount: 1,
    ruffStatus: "completed",
    findingsTruncated: true,
    aiStatus: "completed",
  });
  assert.match(historyDateLabel("2026-11-14T10:00:00Z"), /2026/u);
});

test("appends a cursor page and preserves the returned cursor unchanged", () => {
  let state = analysisHistoryReducer(createAnalysisHistoryState(), { type: "load_succeeded", response: response([item()], "cursor+/=") });
  assert.equal(canLoadMore(state), true);
  state = analysisHistoryReducer(state, { type: "more_started" });
  assert.equal(canLoadMore(state), false);
  state = analysisHistoryReducer(state, { type: "more_succeeded", response: response([item({ analysis_id: "an_02" })], "next-token") });
  assert.deepEqual(state.items.map((record) => record.analysis_id), ["an_01", "an_02"]);
  assert.equal(state.nextCursor, "next-token");
});

test("deduplicates repeated items in later history pages", () => {
  let state = analysisHistoryReducer(createAnalysisHistoryState(), { type: "load_succeeded", response: response([item()], "next") });
  state = analysisHistoryReducer(state, { type: "more_started" });
  state = analysisHistoryReducer(state, { type: "more_succeeded", response: response([item(), item({ analysis_id: "an_02" })]) });
  assert.deepEqual(state.items.map((record) => record.analysis_id), ["an_01", "an_02"]);
  assert.equal(state.nextCursor, null);
  assert.equal(canLoadMore(state), false);
});

test("retries initial load by returning to loading and clears the previous error", () => {
  let state = analysisHistoryReducer(createAnalysisHistoryState(), { type: "load_failed", message: "temporary" });
  assert.equal(state.status, "error");
  state = analysisHistoryReducer(state, { type: "load_started" });
  assert.equal(state.status, "loading");
  assert.equal(state.loadError, null);
});

test("retries a failed next page using the still available cursor", () => {
  let state = analysisHistoryReducer(createAnalysisHistoryState(), { type: "load_succeeded", response: response([item()], "retry-cursor") });
  state = analysisHistoryReducer(state, { type: "more_started" });
  state = analysisHistoryReducer(state, { type: "more_failed", message: "temporary" });
  assert.equal(state.nextCursor, "retry-cursor");
  assert.equal(state.moreStatus, "error");
  assert.equal(canLoadMore(state), true);
  state = analysisHistoryReducer(state, { type: "more_started" });
  assert.equal(state.moreStatus, "loading");
  assert.equal(state.moreError, null);
});

test("asks for confirmation using the actual filename", () => {
  assert.equal(historyDeleteConfirmation("src/main.py"), "Delete src/main.py? This action cannot be undone.");
});

test("successful delete removes the visible record and clears pending state", () => {
  let state = analysisHistoryReducer(createAnalysisHistoryState(), { type: "load_succeeded", response: response([item()]) });
  state = analysisHistoryReducer(state, { type: "delete_started", analysisId: "an_01" });
  assert.equal(canDeleteAnalysis(state, "an_01"), false);
  state = analysisHistoryReducer(state, { type: "delete_succeeded", analysisId: "an_01" });
  assert.deepEqual(state.items, []);
  assert.equal(canDeleteAnalysis(state, "an_01"), true);
  assert.equal(state.notice, "Analysis deleted.");
});

test("missing record delete is treated as absent and can be refreshed", () => {
  const missing = new ApiRequestError("missing", 404, "analysis_not_found");
  assert.equal(isAnalysisMissingError(missing), true);
  let state = analysisHistoryReducer(createAnalysisHistoryState(), { type: "load_succeeded", response: response([item()]) });
  state = analysisHistoryReducer(state, { type: "delete_started", analysisId: "an_01" });
  state = analysisHistoryReducer(state, { type: "delete_missing", analysisId: "an_01" });
  assert.deepEqual(state.items, []);
  assert.match(state.notice, /refreshed/u);
});

test("delete failure retains the item and exposes only a safe message", () => {
  let state = analysisHistoryReducer(createAnalysisHistoryState(), { type: "load_succeeded", response: response([item()]) });
  state = analysisHistoryReducer(state, { type: "delete_started", analysisId: "an_01" });
  state = analysisHistoryReducer(state, { type: "delete_failed", analysisId: "an_01", message: historyErrorMessage(new Error("internal detail"), "delete") });
  assert.equal(state.items.length, 1);
  assert.equal(state.actionError, "We couldn't delete this analysis. Please try again.");
  assert.equal(canDeleteAnalysis(state, "an_01"), true);
});

test("prevents duplicate deletion while an item is pending", () => {
  let state = analysisHistoryReducer(createAnalysisHistoryState(), { type: "load_succeeded", response: response([item()]) });
  state = analysisHistoryReducer(state, { type: "delete_started", analysisId: "an_01" });
  const unchanged = analysisHistoryReducer(state, { type: "delete_started", analysisId: "an_01" });
  assert.equal(canDeleteAnalysis(state, "an_01"), false);
  assert.equal(unchanged, state);
});

test("recognizes expired sessions and returns user-safe guidance", () => {
  const expired = new ApiRequestError("expired", 401, "unauthenticated");
  assert.equal(isExpiredSessionError(expired), true);
  assert.match(historyErrorMessage(expired, "load"), /session has expired/u);
});
