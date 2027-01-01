import { isPersistedAnalysisId } from "./reportDownloads.ts";

export type ApiError = {
  error: { code: string; message: string; request_id: string };
};

export type AnalysisSourceRequest = {
  kind: "text";
  filename: string;
  source_text: string;
};

export type AnalysisRequest = {
  source: AnalysisSourceRequest;
  include_ai_explanation?: boolean;
};

export type AnalysisStatus = "completed";
export type FindingOrigin = "python_ast" | "ruff" | "analysis_engine";
export type FindingSeverity = "info" | "warning" | "error";
export type RuffStatus =
  | "completed"
  | "skipped_empty"
  | "skipped_syntax_error"
  | "unavailable"
  | "timed_out"
  | "failed";
export type AIAssistanceStatus = "not_requested" | "completed" | "unavailable";

export type FindingResponse = {
  finding_id: string;
  category: "static_analysis";
  rule_id: string;
  origin: FindingOrigin;
  title: string;
  message: string;
  severity: FindingSeverity;
  file_path: string;
  line_start: number;
  line_end: number;
  column_start: number;
  source_location: string;
};

export type SuggestionResponse = {
  suggestion_id: string;
  text: string;
  advisory: true;
  model_identifier: string;
};

export type AIAssistanceResponse = {
  status: AIAssistanceStatus;
  code: string | null;
};

export type AnalysisResponse = {
  request_id: string;
  analysis_id: string;
  status: AnalysisStatus;
  created_at: string;
  completed_at: string;
  filename: string;
  ruff_status: RuffStatus;
  ruff_message: string | null;
  findings_truncated: boolean;
  findings: FindingResponse[];
  suggestions: SuggestionResponse[];
  ai_assistance: AIAssistanceResponse;
};

export type AnalysisHistoryItem = {
  analysis_id: string;
  status: AnalysisStatus;
  filename: string;
  created_at: string;
  completed_at: string;
  finding_count: number;
  suggestion_count: number;
  ruff_status: RuffStatus;
  findings_truncated: boolean;
  ai_status: AIAssistanceStatus;
};

export type AnalysisHistoryResponse = {
  items: AnalysisHistoryItem[];
  next_cursor: string | null;
};

export const REPORT_FORMATS = ["json", "sarif", "html", "pdf"] as const;
export type ReportFormat = (typeof REPORT_FORMATS)[number];

export type AnalysisReportDownload = {
  blob: Blob;
  filename: string;
};

export const MAX_ANALYSIS_HISTORY_PAGE_SIZE = 50;

function isOneOf<T extends string>(value: unknown, values: readonly T[]): value is T {
  return typeof value === "string" && values.includes(value as T);
}

function isRuffStatus(value: unknown): value is RuffStatus {
  return isOneOf(value, [
    "completed",
    "skipped_empty",
    "skipped_syntax_error",
    "unavailable",
    "timed_out",
    "failed",
  ]);
}

function isAIAssistanceStatus(value: unknown): value is AIAssistanceStatus {
  return isOneOf(value, ["not_requested", "completed", "unavailable"]);
}

function isFindingResponse(value: unknown): value is FindingResponse {
  if (!isRecord(value)) return false;
  return (
    typeof value.finding_id === "string" &&
    value.category === "static_analysis" &&
    typeof value.rule_id === "string" &&
    isOneOf(value.origin, ["python_ast", "ruff", "analysis_engine"]) &&
    typeof value.title === "string" &&
    typeof value.message === "string" &&
    isOneOf(value.severity, ["info", "warning", "error"]) &&
    typeof value.file_path === "string" &&
    Number.isInteger(value.line_start) &&
    Number.isInteger(value.line_end) &&
    Number.isInteger(value.column_start) &&
    typeof value.source_location === "string"
  );
}

function isSuggestionResponse(value: unknown): value is SuggestionResponse {
  if (!isRecord(value)) return false;
  return (
    typeof value.suggestion_id === "string" &&
    typeof value.text === "string" &&
    value.advisory === true &&
    typeof value.model_identifier === "string"
  );
}

function isAnalysisResponse(value: unknown): value is AnalysisResponse {
  if (!isRecord(value) || !isRecord(value.ai_assistance)) return false;
  return (
    typeof value.request_id === "string" &&
    typeof value.analysis_id === "string" &&
    value.status === "completed" &&
    typeof value.created_at === "string" &&
    typeof value.completed_at === "string" &&
    typeof value.filename === "string" &&
    isRuffStatus(value.ruff_status) &&
    (value.ruff_message === null || typeof value.ruff_message === "string") &&
    typeof value.findings_truncated === "boolean" &&
    Array.isArray(value.findings) &&
    value.findings.length <= 100 &&
    value.findings.every(isFindingResponse) &&
    Array.isArray(value.suggestions) &&
    value.suggestions.length <= 10 &&
    value.suggestions.every(isSuggestionResponse) &&
    isAIAssistanceStatus(value.ai_assistance.status) &&
    (value.ai_assistance.code === null || typeof value.ai_assistance.code === "string")
  );
}

function isAnalysisHistoryItem(value: unknown): value is AnalysisHistoryItem {
  if (!isRecord(value)) return false;
  return (
    typeof value.analysis_id === "string" &&
    value.status === "completed" &&
    typeof value.filename === "string" &&
    typeof value.created_at === "string" &&
    typeof value.completed_at === "string" &&
    Number.isInteger(value.finding_count) &&
    Number(value.finding_count) >= 0 &&
    Number(value.finding_count) <= 100 &&
    Number.isInteger(value.suggestion_count) &&
    Number(value.suggestion_count) >= 0 &&
    Number(value.suggestion_count) <= 10 &&
    isRuffStatus(value.ruff_status) &&
    typeof value.findings_truncated === "boolean" &&
    isAIAssistanceStatus(value.ai_status)
  );
}

function isAnalysisHistoryResponse(value: unknown): value is AnalysisHistoryResponse {
  return (
    isRecord(value) &&
    Array.isArray(value.items) &&
    value.items.length <= MAX_ANALYSIS_HISTORY_PAGE_SIZE &&
    value.items.every(isAnalysisHistoryItem) &&
    (value.next_cursor === null || typeof value.next_cursor === "string")
  );
}

export type SessionState =
  | { status: "checking" }
  | { status: "authenticated"; csrfToken: string }
  | { status: "unauthenticated" }
  | { status: "error"; message: string };

const apiBase = (import.meta.env?.VITE_API_BASE_URL ?? "").replace(/\/$/, "");
const reportRequests = new Map<string, Promise<AnalysisReportDownload>>();

export class ApiRequestError extends Error {
  readonly status: number;
  readonly code: string | null;
  readonly requestId: string | null;

  constructor(
    message: string,
    status: number,
    code: string | null = null,
    requestId: string | null = null,
  ) {
    super(message);
    this.name = "ApiRequestError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isApiError(value: unknown): value is ApiError {
  if (!isRecord(value) || !isRecord(value.error)) return false;
  const { code, message, request_id: requestId } = value.error;
  return (
    typeof code === "string" &&
    typeof message === "string" &&
    typeof requestId === "string"
  );
}

async function request<T>(
  path: string,
  init: RequestInit = {},
  validateResponse?: (value: unknown) => value is T,
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${apiBase}${path}`, {
      ...init,
      credentials: "include",
      headers: { Accept: "application/json", ...init.headers },
    });
  } catch {
    throw new ApiRequestError("We couldn't reach ProofTest AI. Check your connection and try again.", 0);
  }

  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    const apiError = isApiError(body) ? body.error : null;
    throw new ApiRequestError(
      apiError?.message ?? "The request could not be completed. Please try again.",
      response.status,
      apiError?.code ?? null,
      apiError?.request_id ?? null,
    );
  }

  if (response.status === 204) return undefined as T;
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    throw new ApiRequestError(
      "The server returned an unexpected response. Please try again.",
      response.status,
    );
  }
  if (validateResponse && !validateResponse(body)) {
    throw new ApiRequestError(
      "The server returned an unexpected response. Please try again.",
      response.status,
    );
  }
  return body as T;
}

export async function loadSession(): Promise<SessionState> {
  try {
    const response = await request<{ csrf_token: string }>("/auth/csrf", { cache: "no-store" });
    return { status: "authenticated", csrfToken: response.csrf_token };
  } catch (error) {
    if (error instanceof ApiRequestError && error.status === 401) return { status: "unauthenticated" };
    return {
      status: "error",
      message: error instanceof Error ? error.message : "Session status is unavailable.",
    };
  }
}

export async function logout(csrfToken: string): Promise<void> {
  await request<void>("/auth/logout", {
    method: "POST",
    headers: { "X-CSRF-Token": csrfToken },
  });
}

export async function createAnalysis(
  analysisRequest: AnalysisRequest,
  csrfToken: string | null | undefined,
): Promise<AnalysisResponse> {
  if (typeof csrfToken !== "string" || csrfToken.trim().length === 0) {
    throw new ApiRequestError(
      "Your session security token is unavailable. Refresh your session and try again.",
      403,
      "csrf_invalid",
    );
  }

  const body: AnalysisRequest = {
    source: analysisRequest.source,
    include_ai_explanation: analysisRequest.include_ai_explanation ?? false,
  };

  return request<AnalysisResponse>(
    "/api/v1/analyses",
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": csrfToken,
      },
      body: JSON.stringify(body),
    },
    isAnalysisResponse,
  );
}

export async function listAnalyses(
  limit?: number,
  cursor?: string | null,
): Promise<AnalysisHistoryResponse> {
  if (
    limit !== undefined &&
    (!Number.isInteger(limit) || limit < 1 || limit > MAX_ANALYSIS_HISTORY_PAGE_SIZE)
  ) {
    throw new ApiRequestError(
      `History page size must be an integer from 1 to ${MAX_ANALYSIS_HISTORY_PAGE_SIZE}.`,
      422,
      "invalid_input",
    );
  }

  const query = new URLSearchParams();
  if (limit !== undefined) query.set("limit", String(limit));
  if (cursor !== undefined && cursor !== null) query.set("cursor", cursor);
  const queryString = query.toString();

  return request<AnalysisHistoryResponse>(
    `/api/v1/analyses${queryString ? `?${queryString}` : ""}`,
    {},
    isAnalysisHistoryResponse,
  );
}

export async function getAnalysis(analysisId: string): Promise<AnalysisResponse> {
  return request<AnalysisResponse>(
    `/api/v1/analyses/${encodeURIComponent(analysisId)}`,
    {},
    isAnalysisResponse,
  );
}

const reportAcceptTypes: Record<ReportFormat, string> = {
  json: "application/json",
  sarif: "application/sarif+json",
  html: "text/html",
  pdf: "application/pdf",
};

function reportFallbackFilename(analysisId: string, format: ReportFormat): string {
  return `prooftest-analysis-${analysisId}.${format}`;
}

function parseReportFilename(
  contentDisposition: string | null,
  analysisId: string,
  format: ReportFormat,
): string {
  const fallback = reportFallbackFilename(analysisId, format);
  if (!contentDisposition) return fallback;

  const encodedName = /(?:^|;)\s*filename\*\s*=\s*UTF-8''([^;]+)/i.exec(contentDisposition);
  const plainName = /(?:^|;)\s*filename\s*=\s*(?:"((?:\\.|[^"])*)"|([^;]*))/i.exec(
    contentDisposition,
  );
  let candidate: string | undefined;
  try {
    if (encodedName) candidate = decodeURIComponent(encodedName[1].trim());
    else if (plainName) {
      candidate = (plainName[1] ?? plainName[2] ?? "").trim().replace(/\\(.)/g, "$1");
    }
  } catch {
    return fallback;
  }

  // The backend uses this generated form. Reject paths, control characters, and any
  // unexpected filename instead of trusting a header as a filesystem path.
  return candidate === fallback ? candidate : fallback;
}

async function fetchAnalysisReport(
  analysisId: string,
  format: ReportFormat,
): Promise<AnalysisReportDownload> {
  const safeMessage = "The report could not be downloaded. Please try again.";
  let response: Response;
  try {
    response = await fetch(
      `${apiBase}/api/v1/analyses/${encodeURIComponent(analysisId)}/reports/${format}`,
      {
        credentials: "include",
        headers: { Accept: reportAcceptTypes[format] },
      },
    );
  } catch {
    throw new ApiRequestError(safeMessage, 0);
  }

  if (!response.ok) {
    // Read only to recognize the standard envelope; never surface its contents.
    let hasApiErrorEnvelope = false;
    try {
      hasApiErrorEnvelope = isApiError(await response.clone().json());
    } catch {
      // Non-JSON failures use the same safe user-facing error.
    }
    throw new ApiRequestError(safeMessage, response.status, hasApiErrorEnvelope ? "report_download_failed" : null);
  }

  if (response.headers.get("content-type")?.toLowerCase().includes("json")) {
    try {
      if (isApiError(await response.clone().json())) {
        throw new ApiRequestError(safeMessage, response.status, "report_download_failed");
      }
    } catch (error) {
      if (error instanceof ApiRequestError) throw error;
      // Valid JSON report bodies are still downloaded as blobs.
    }
  }

  try {
    return {
      blob: await response.blob(),
      filename: parseReportFilename(response.headers.get("content-disposition"), analysisId, format),
    };
  } catch {
    throw new ApiRequestError(safeMessage, response.status);
  }
}

export function downloadAnalysisReport(
  analysisId: string,
  format: ReportFormat,
): Promise<AnalysisReportDownload> {
  if (!isPersistedAnalysisId(analysisId)) {
    return Promise.reject(new ApiRequestError("The report could not be downloaded. Please try again.", 404));
  }
  if (!REPORT_FORMATS.includes(format)) {
    return Promise.reject(new ApiRequestError("The report could not be downloaded. Please try again.", 422));
  }

  const key = `${analysisId}:${format}`;
  const existing = reportRequests.get(key);
  if (existing) return existing;

  const pending = fetchAnalysisReport(analysisId, format);
  reportRequests.set(key, pending);
  void pending.finally(() => {
    if (reportRequests.get(key) === pending) reportRequests.delete(key);
  }).catch(() => undefined);
  return pending;
}

export async function deleteAnalysis(
  analysisId: string,
  csrfToken: string | null | undefined,
): Promise<void> {
  if (typeof csrfToken !== "string" || csrfToken.trim().length === 0) {
    throw new ApiRequestError(
      "Your session security token is unavailable. Refresh your session and try again.",
      403,
      "csrf_invalid",
    );
  }

  await request<void>(`/api/v1/analyses/${encodeURIComponent(analysisId)}`, {
    method: "DELETE",
    headers: { "X-CSRF-Token": csrfToken },
  });
}

export function loginUrl(): string {
  return `${apiBase}/auth/login`;
}

export async function deviceProfile(): Promise<{key:string, google:{name?:string,email?:string}}> {
  const body = await request<{key:string,google:{name?:string,email?:string}}>("/auth/profile-key", {cache:"no-store"});
  if (typeof body?.key !== "string" || !/^[0-9a-f]{64}$/.test(body.key)) {
    throw new Error("Account unavailable");
  }
  return body;
}

export type GeminiReview = {
  explanation: string;
  example: string;
  corrected_code: string;
  check: null | {remaining:number; truncated:boolean; incomplete:boolean; issues:{line:number;title:string}[]};
};

export function requestGemini(analysis_id:string, source:string, csrf:string, requirements?:string, repair=false) {
  return request<GeminiReview>("/api/v1/analyses/gemini", {
    method:"POST",
    headers:{"Content-Type":"application/json","X-CSRF-Token":csrf},
    body:JSON.stringify({analysis_id,source,consent:true,...(repair?{repair:true}:{}),...(requirements?{requirements,share_requirements:true}:{})}),
    cache:"no-store",
  });
}

export type PythonOutcome = {
  status:"compile_error"|"blocked"|"passed"|"mismatch"|"timeout"|"resource_limit"|"runtime_error"|"output_limit"|"invalid_output";
  stdout?:string;
};
type QueueTicket = {ticket:string; position:number; state:"waiting"|"ready"};
type TestReport = {results:PythonOutcome[];draft_sha256:string};
export async function runPythonTests(
  analysis_id:string, csrf:string, draft:string, cases:{stdin:string;expected:string}[],
  automated=false, active=()=>true, notify:(message:string)=>void=()=>{},
): Promise<TestReport> {
  const post = <T>(path:string, body:unknown) => request<T>("/api/v1/analyses/"+path,{
    method:"POST",headers:{"Content-Type":"application/json","X-CSRF-Token":csrf},
    body:JSON.stringify(body),cache:"no-store",
  });
  function validate(report:TestReport){
    const normalize=(value:string)=>value.replace(/\r\n/g,"\n").replace(/\n$/,"");
    if(!Array.isArray(report.results)||report.results.length!==cases.length||
      !report.draft_sha256 || report.results.some((r,i)=>
        !r || !["compile_error","blocked","passed","mismatch","timeout","resource_limit","runtime_error","output_limit","invalid_output"].includes(r.status) ||
        (["passed","mismatch"].includes(r.status) && (typeof r.stdout!=="string"||
          (normalize(r.stdout)===normalize(cases[i].expected))!==(r.status==="passed"))))){
      throw new ApiRequestError("Incomplete or inconsistent test evidence. Please retry.",502,"invalid_evidence");
    }
    return report;
  }
  const payload = {analysis_id,draft,cases,consent:true,...(automated?{automated:true}:{})};
  const response = await post<TestReport|QueueTicket>("code-tests",{...payload,enqueue:true});
  if ("results" in response) return validate(response);
  const ticket = response.ticket;
  let current = response;
  try {
    while (current.state === "waiting" && active()) {
      notify("Queue position "+current.position+" - Waiting for sandbox");
      await new Promise(resolve=>setTimeout(resolve,1500));
      if (active()) current = await post<QueueTicket>("sandbox-queue",{ticket,action:"poll"});
    }
    if (!active() || current.state !== "ready") {
      await post("sandbox-queue",{ticket,action:"cancel"}).catch(()=>{});
      throw new ApiRequestError("Queue request cancelled.",409,"cancelled");
    }
  } finally {
    notify("");
  }
  return validate(await post<TestReport>("code-tests",{...payload,ticket}));
}

export const githubLoginUrl = () => `${apiBase}/auth/github/login`;

export async function githubAvailable(signal: AbortSignal): Promise<boolean> {
  const response = await fetch(`${apiBase}/auth/providers`, { signal, cache: "no-store" });
  return response.ok && (await response.json()).github === true;
}
