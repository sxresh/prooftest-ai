import { ApiRequestError, type AnalysisHistoryItem, type AnalysisHistoryResponse } from "./api.ts";

export type HistoryLoadStatus = "loading" | "ready" | "error";
export type HistoryMoreStatus = "idle" | "loading" | "error";

export type AnalysisHistoryState = {
  status: HistoryLoadStatus;
  items: AnalysisHistoryItem[];
  nextCursor: string | null;
  isRefreshing: boolean;
  loadError: string | null;
  moreStatus: HistoryMoreStatus;
  moreError: string | null;
  deletingIds: Set<string>;
  actionError: string | null;
  notice: string | null;
};

export type AnalysisHistoryAction =
  | { type: "load_started" }
  | { type: "load_succeeded"; response: AnalysisHistoryResponse }
  | { type: "load_failed"; message: string }
  | { type: "more_started" }
  | { type: "more_succeeded"; response: AnalysisHistoryResponse }
  | { type: "more_failed"; message: string }
  | { type: "delete_started"; analysisId: string }
  | { type: "delete_succeeded"; analysisId: string }
  | { type: "delete_missing"; analysisId: string }
  | { type: "delete_failed"; analysisId: string; message: string }
  | { type: "clear_messages" };

export function createAnalysisHistoryState(): AnalysisHistoryState {
  return {
    status: "loading",
    items: [],
    nextCursor: null,
    isRefreshing: false,
    loadError: null,
    moreStatus: "idle",
    moreError: null,
    deletingIds: new Set(),
    actionError: null,
    notice: null,
  };
}

export function canLoadMore(state: AnalysisHistoryState): boolean {
  return state.status === "ready" && state.nextCursor !== null && state.moreStatus !== "loading";
}

export function canDeleteAnalysis(state: AnalysisHistoryState, analysisId: string): boolean {
  return !state.deletingIds.has(analysisId);
}

export function analysisHistoryReducer(
  state: AnalysisHistoryState,
  action: AnalysisHistoryAction,
): AnalysisHistoryState {
  switch (action.type) {
    case "load_started":
      return {
        ...state,
        status: state.items.length > 0 ? "ready" : "loading",
        isRefreshing: state.items.length > 0,
        loadError: null,
        moreStatus: "idle",
        moreError: null,
      };
    case "load_succeeded":
      return {
        ...state,
        status: "ready",
        items: action.response.items,
        nextCursor: action.response.next_cursor,
        isRefreshing: false,
        loadError: null,
        moreStatus: "idle",
        moreError: null,
      };
    case "load_failed":
      return {
        ...state,
        status: state.items.length > 0 ? "ready" : "error",
        isRefreshing: false,
        loadError: action.message,
      };
    case "more_started":
      if (!canLoadMore(state)) return state;
      return { ...state, moreStatus: "loading", moreError: null };
    case "more_succeeded": {
      const existingIds = new Set(state.items.map((item) => item.analysis_id));
      const newItems = action.response.items.filter((item) => !existingIds.has(item.analysis_id));
      return {
        ...state,
        items: [...state.items, ...newItems],
        nextCursor: action.response.next_cursor,
        moreStatus: "idle",
        moreError: null,
      };
    }
    case "more_failed":
      return { ...state, moreStatus: "error", moreError: action.message };
    case "delete_started":
      if (!canDeleteAnalysis(state, action.analysisId)) return state;
      return {
        ...state,
        deletingIds: new Set(state.deletingIds).add(action.analysisId),
        actionError: null,
        notice: null,
      };
    case "delete_succeeded":
      return {
        ...state,
        items: state.items.filter((item) => item.analysis_id !== action.analysisId),
        deletingIds: withoutId(state.deletingIds, action.analysisId),
        actionError: null,
        notice: "Analysis deleted.",
      };
    case "delete_missing":
      return {
        ...state,
        items: state.items.filter((item) => item.analysis_id !== action.analysisId),
        deletingIds: withoutId(state.deletingIds, action.analysisId),
        actionError: null,
        notice: "That analysis was already absent. History has been refreshed.",
      };
    case "delete_failed":
      return {
        ...state,
        deletingIds: withoutId(state.deletingIds, action.analysisId),
        actionError: action.message,
        notice: null,
      };
    case "clear_messages":
      return { ...state, actionError: null, notice: null };
  }
}

function withoutId(values: Set<string>, id: string): Set<string> {
  const result = new Set(values);
  result.delete(id);
  return result;
}

export function historyItemDisplay(item: AnalysisHistoryItem) {
  return {
    filename: item.filename,
    createdAt: item.created_at,
    completedAt: item.completed_at,
    findingCount: item.finding_count,
    suggestionCount: item.suggestion_count,
    ruffStatus: item.ruff_status,
    findingsTruncated: item.findings_truncated,
    aiStatus: item.ai_status,
  };
}

export function historyDateLabel(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(date);
}

export function historyDeleteConfirmation(filename: string): string {
  return `Delete ${filename}? This action cannot be undone.`;
}

export function isExpiredSessionError(error: unknown): boolean {
  return error instanceof ApiRequestError && (error.status === 401 || error.code === "unauthenticated");
}

export function isAnalysisMissingError(error: unknown): boolean {
  return error instanceof ApiRequestError && error.status === 404 && error.code === "analysis_not_found";
}

export function historyErrorMessage(error: unknown, action: "load" | "delete"): string {
  if (isExpiredSessionError(error)) return "Your session has expired. Sign in again to continue.";
  if (error instanceof ApiRequestError && error.code === "csrf_invalid") {
    return "Your session security token needs to be refreshed. Reload the app and try again.";
  }
  if (error instanceof ApiRequestError && error.code === "origin_not_allowed") {
    return "This request did not come from an allowed app origin. Reload the app and try again.";
  }
  if (error instanceof ApiRequestError && error.code === "invalid_cursor") {
    return "This history page is no longer available. Refresh history and try again.";
  }
  if (error instanceof ApiRequestError && error.code === "analysis_unavailable") {
    return action === "load"
      ? "Analysis history is temporarily unavailable. Please try again."
      : "The analysis could not be deleted right now. Please try again.";
  }
  return action === "load"
    ? "We couldn't load analysis history. Please try again."
    : "We couldn't delete this analysis. Please try again.";
}
