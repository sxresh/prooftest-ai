import { ApiRequestError, getAnalysis, type AnalysisResponse } from "./api.ts";

export type AnalysisDetailResult =
  | { status: "invalid_id" }
  | { status: "loaded"; response: AnalysisResponse }
  | { status: "not_found" }
  | { status: "unauthenticated" }
  | { status: "unavailable" }
  | { status: "error" };

const PUBLIC_ANALYSIS_ID = /^an_[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/iu;

export function isValidAnalysisId(analysisId: string | undefined): analysisId is string {
  return typeof analysisId === "string" && PUBLIC_ANALYSIS_ID.test(analysisId);
}

export async function loadAnalysisDetail(
  analysisId: string | undefined,
  load: (id: string) => Promise<AnalysisResponse> = getAnalysis,
): Promise<AnalysisDetailResult> {
  if (!isValidAnalysisId(analysisId)) return { status: "invalid_id" };
  try {
    return { status: "loaded", response: await load(analysisId) };
  } catch (error) {
    if (error instanceof ApiRequestError) {
      if (error.status === 401 || error.code === "unauthenticated") return { status: "unauthenticated" };
      if (error.status === 404) return { status: "not_found" };
      if (error.status === 503) return { status: "unavailable" };
    }
    return { status: "error" };
  }
}

export type AnalysisDetailErrorStatus = Exclude<AnalysisDetailResult["status"], "loaded">;

export function analysisDetailErrorMessage(status: AnalysisDetailErrorStatus): string {
  switch (status) {
    case "invalid_id":
      return "This analysis link is not valid. Return to history and choose an analysis.";
    case "not_found":
      return "This analysis is unavailable. It may have expired, been deleted, or belong to another account.";
    case "unauthenticated":
      return "Your session has expired. Sign in again to view this analysis.";
    case "unavailable":
      return "Analysis details are temporarily unavailable. Please try again.";
    case "error":
      return "We couldn't load this analysis. Please try again.";
  }
}
