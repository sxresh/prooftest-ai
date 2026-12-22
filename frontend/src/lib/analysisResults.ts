import type { AnalysisResponse, FindingResponse, FindingSeverity, RuffStatus } from "./api";

export type SeverityFilter = "all" | FindingSeverity;
export type FindingCounts = Record<SeverityFilter, number>;
export type FindingsPresentationState = "clean" | "filtered_empty" | "list";

export function hasAnalysisResponse(response: AnalysisResponse | null): response is AnalysisResponse {
  return response !== null;
}

export function findingsPresentationState(totalCount: number, visibleCount: number): FindingsPresentationState {
  if (totalCount === 0) return "clean";
  return visibleCount === 0 ? "filtered_empty" : "list";
}

export function shouldShowTruncationWarning(findingsTruncated: boolean): boolean {
  return findingsTruncated;
}

export function countFindings(findings: FindingResponse[]): FindingCounts {
  return findings.reduce<FindingCounts>(
    (counts, finding) => {
      counts.all += 1;
      counts[finding.severity] += 1;
      return counts;
    },
    { all: 0, error: 0, warning: 0, info: 0 },
  );
}

export function filterFindings(findings: FindingResponse[], filter: SeverityFilter): FindingResponse[] {
  return filter === "all" ? findings : findings.filter((finding) => finding.severity === filter);
}

export function ruffStatusLabel(status: RuffStatus): string {
  const labels: Record<RuffStatus, string> = {
    completed: "Completed",
    skipped_empty: "Skipped · empty source",
    skipped_syntax_error: "Skipped · syntax error",
    unavailable: "Unavailable",
    timed_out: "Timed out",
    failed: "Failed",
  };
  return labels[status];
}

export function isSyntaxFinding(finding: FindingResponse): boolean {
  return finding.rule_id === "PY-SYNTAX";
}

export function analysisTimestamps(response: AnalysisResponse): Array<[string, string]> {
  return [
    ["Created", response.created_at],
    ["Completed", response.completed_at],
  ];
}
