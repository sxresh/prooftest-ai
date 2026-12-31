import { language } from "./repairs.ts";
import { ApiRequestError } from "./api.ts";

export const MAX_SOURCE_BYTES = 2 * 1024 * 1024;
export const MAX_SOURCE_LINES = 50_000;
export const MAX_FILENAME_LENGTH = 512;

export type AnalysisInputValidation = {
  filenameError: string | null;
  sourceError: string | null;
  characterCount: number;
  sourceBytes: number;
  sourceLines: number;
};

function hasIllFormedUnicode(value: string): boolean {
  for (let index = 0; index < value.length; index += 1) {
    const codeUnit = value.charCodeAt(index);
    if (codeUnit >= 0xd800 && codeUnit <= 0xdbff) {
      if (index + 1 >= value.length) return true;
      const nextCodeUnit = value.charCodeAt(index + 1);
      if (nextCodeUnit < 0xdc00 || nextCodeUnit > 0xdfff) return true;
      index += 1;
    } else if (codeUnit >= 0xdc00 && codeUnit <= 0xdfff) {
      return true;
    }
  }
  return false;
}

function countSourceLines(source: string): number {
  if (source.length === 0) return 0;
  const lineBreaks = /\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]/u;
  const parts = source.split(lineBreaks);
  if (lineBreaks.test(source.at(-1) ?? "")) parts.pop();
  return parts.length;
}

function validateFilename(filename: string): string | null {
  if (filename.length === 0) return "Enter a source filename.";
  if (hasIllFormedUnicode(filename)) return "Use a relative filename ending in .py, .java, .cpp, .c, .js, .ts or .go.";
  if (Array.from(filename).length > MAX_FILENAME_LENGTH) {
    return `Use a filename with ${MAX_FILENAME_LENGTH} characters or fewer.`;
  }

  const normalized = filename.replaceAll("\\", "/");
  const segments = normalized.split("/");
  const hasControlCharacter = Array.from(filename).some((character) => {
    const codePoint = character.codePointAt(0) ?? 0;
    return codePoint < 32 || codePoint === 127;
  });
  const hasWindowsDrive = /^[a-zA-Z]:/u.test(normalized);
  const hasUnsafeSegment = segments.some((segment) => segment === "" || segment === "." || segment === "..");

  if (
    hasControlCharacter ||
    normalized.startsWith("/") ||
    hasWindowsDrive ||
    hasUnsafeSegment ||
    !language(segments.at(-1) ?? "")
  ) {
    return "Use a relative filename ending in .py, .java, .cpp, .c, .js, .ts or .go.";
  }
  return null;
}

export function validateAnalysisInput(filename: string, source: string): AnalysisInputValidation {
  const sourceBytes = new TextEncoder().encode(source).byteLength;
  const sourceLines = countSourceLines(source);
  let sourceError: string | null = null;

  if (source.trim().length === 0) {
    sourceError = "Add source before starting an analysis.";
  } else if (hasIllFormedUnicode(source)) {
    sourceError = "Source contains invalid Unicode text. Replace the unsupported character and try again.";
  } else if (sourceBytes > MAX_SOURCE_BYTES) {
    sourceError = "Source exceeds the 2 MiB limit. Remove some code and try again.";
  } else if (sourceLines > MAX_SOURCE_LINES) {
    sourceError = "Source exceeds the 50,000-line limit. Remove some lines and try again.";
  }

  return {
    filenameError: validateFilename(filename),
    sourceError,
    characterCount: Array.from(source).length,
    sourceBytes,
    sourceLines,
  };
}

export function analysisErrorMessage(error: unknown): string {
  if (!(error instanceof ApiRequestError)) {
    return "We couldn't complete the analysis. Please try again.";
  }

  if (error.status === 401 || error.code === "unauthenticated") {
    return "Your session has expired. Sign in again to continue.";
  }
  if (error.code === "origin_not_allowed") {
    return "This request did not come from an allowed app origin. Reload the app and try again.";
  }
  if (error.code === "csrf_invalid") {
    return "Your session security token needs to be refreshed. Reload the app and try again.";
  }
  if (error.code === "analysis_already_active") {
    return "An analysis is already in progress. Wait for it to finish before trying again.";
  }
  if (error.code === "request_too_large") {
    return "The request is too large. Check the source size and line limits, then try again.";
  }
  if (error.code === "rate_limit_exceeded") {
    return "The analysis request limit has been reached. Try again later.";
  }
  if (error.code === "invalid_request" || error.code === "invalid_input") {
    return "The analysis request could not be validated. Check the filename and source, then try again.";
  }
  if (error.code === "analysis_unavailable") {
    return "Analysis is temporarily unavailable. Please try again.";
  }
  return "We couldn't complete the analysis. Please try again.";
}
