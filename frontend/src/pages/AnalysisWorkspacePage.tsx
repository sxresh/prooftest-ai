import {
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  FileCode2,
  LoaderCircle,
  LockKeyhole,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { useNavigate, useOutletContext } from "react-router";
import { Button, TextInput } from "../components/ui";
import {
  ApiRequestError,
  createAnalysis,
  type SessionState,
} from "../lib/api";
import { useAnalysisResult } from "../lib/analysisResultContext";
import {
  MAX_SOURCE_BYTES,
  MAX_SOURCE_LINES,
  analysisErrorMessage,
  validateAnalysisInput,
} from "../lib/analysisWorkspace";

type AppOutletContext = { session: SessionState };

export function AnalysisWorkspacePage() {
  const { session } = useOutletContext<AppOutletContext>();
  const { analysisResponse, setAnalysisResponse } = useAnalysisResult();
  const navigate = useNavigate();
  const [filename, setFilename] = useState("main.py");
  const [source, setSource] = useState("");
  const [validationAttempted, setValidationAttempted] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [submissionError, setSubmissionError] = useState<string | null>(null);
  const submittingRef = useRef(false);
  const filenameInputRef = useRef<HTMLInputElement>(null);
  const sourceInputRef = useRef<HTMLTextAreaElement>(null);
  const lineNumberRef = useRef<HTMLPreElement>(null);
  const pageHeadingRef = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    setAnalysisResponse(null);
    pageHeadingRef.current?.focus();
  }, [setAnalysisResponse]);

  const validation = useMemo(() => validateAnalysisInput(filename, source), [filename, source]);
  const hasValidationErrors = Boolean(validation.filenameError || validation.sourceError);
  const visibleLineCount = Math.max(1, Math.min(validation.sourceLines, MAX_SOURCE_LINES + 1));
  const lineNumbers = useMemo(
    () => Array.from({ length: visibleLineCount }, (_value, index) => index + 1).join("\n"),
    [visibleLineCount],
  );

  function clearPreviousResult() {
    setAnalysisResponse(null);
    setSubmissionError(null);
  }

  function handleFilenameChange(value: string) {
    setFilename(value);
    clearPreviousResult();
  }

  function handleSourceChange(value: string) {
    setSource(value);
    clearPreviousResult();
  }

  function handleEditorScroll() {
    if (sourceInputRef.current && lineNumberRef.current) {
      lineNumberRef.current.scrollTop = sourceInputRef.current.scrollTop;
    }
  }

  function handleEditorKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key !== "Tab" || event.shiftKey) return;
    event.preventDefault();
    const editor = event.currentTarget;
    const { selectionEnd, selectionStart } = editor;
    setSource((current) => `${current.slice(0, selectionStart)}    ${current.slice(selectionEnd)}`);
    clearPreviousResult();
    requestAnimationFrame(() => {
      const updatedEditor = sourceInputRef.current;
      if (updatedEditor) {
        updatedEditor.focus();
        updatedEditor.setSelectionRange(selectionStart + 4, selectionStart + 4);
      }
    });
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submittingRef.current) return;
    setValidationAttempted(true);
    setSubmissionError(null);

    if (hasValidationErrors) {
      if (validation.filenameError) filenameInputRef.current?.focus();
      else sourceInputRef.current?.focus();
      return;
    }

    if (session.status !== "authenticated") {
      navigate("/login", { replace: true, state: { reason: "session" } });
      return;
    }

    submittingRef.current = true;
    setIsSubmitting(true);
    setAnalysisResponse(null);

    try {
      const response = await createAnalysis(
        {
          source: { kind: "text", filename, source_text: source },
          include_ai_explanation: false,
        },
        session.csrfToken,
      );
      setAnalysisResponse(response);
    } catch (error) {
      if (error instanceof ApiRequestError && error.status === 401) {
        navigate("/login", { replace: true, state: { reason: "session" } });
        return;
      }
      setSubmissionError(analysisErrorMessage(error));
    } finally {
      submittingRef.current = false;
      setIsSubmitting(false);
    }
  }

  const filenameError = validationAttempted ? validation.filenameError : null;
  const sourceError = validationAttempted ? validation.sourceError : null;

  return (
    <div className="analysis-workspace-page">
      <div className="analysis-page-heading">
        <div>
          <p className="eyebrow">PYTHON STATIC ANALYSIS</p>
          <h1 ref={pageHeadingRef} tabIndex={-1}>New analysis</h1>
          <p>Choose a Python file and inspect its structure with AST and Ruff.</p>
        </div>
        <span className="analysis-private-note"><ShieldCheck size={16} /> Your source is never executed</span>
      </div>

      <form aria-busy={isSubmitting} className="analysis-form" onSubmit={(event) => void handleSubmit(event)}>
        <div className="analysis-form-toolbar">
          <div className="analysis-file-field">
            <TextInput
              ref={filenameInputRef}
              autoComplete="off"
              disabled={isSubmitting}
              error={filenameError}
              helpText="A relative path ending in .py"
              id="analysis-filename"
              label="Python filename"
              leadingIcon={<FileCode2 aria-hidden="true" size={16} />}
              onChange={(event) => handleFilenameChange(event.target.value)}
              value={filename}
              wrapperClassName="analysis-filename-control"
              className="analysis-filename-input"
            />
          </div>
          <div className="analysis-engine-note">
            <span>ANALYSIS ENGINE</span>
            <strong>Python AST <i /> Ruff</strong>
          </div>
        </div>

        <section aria-labelledby="analysis-editor-label" className="analysis-editor-section">
          <div className="analysis-editor-heading">
            <div>
              <h2 id="analysis-editor-label">Source code</h2>
              <p>Paste Python source here. The analysis runs without executing your code.</p>
            </div>
            <span className="editor-language-mark">PY</span>
          </div>

          <div className={`analysis-editor-frame${sourceError ? " has-error" : ""}`}>
            <pre aria-hidden="true" className="analysis-line-numbers" ref={lineNumberRef}>{lineNumbers}</pre>
            <textarea
              ref={sourceInputRef}
              aria-describedby={sourceError ? "analysis-source-error analysis-source-metrics" : "analysis-source-help analysis-source-metrics"}
              aria-invalid={Boolean(sourceError)}
              aria-label="Python source code"
              autoCapitalize="off"
              autoComplete="off"
              autoCorrect="off"
              disabled={isSubmitting}
              onChange={(event) => handleSourceChange(event.target.value)}
              onKeyDown={handleEditorKeyDown}
              onScroll={handleEditorScroll}
              placeholder="# Paste Python source here"
              spellCheck={false}
              value={source}
              wrap="off"
            />
          </div>
          {sourceError ? (
            <p className="analysis-field-error" id="analysis-source-error" role="alert">{sourceError}</p>
          ) : (
            <p className="analysis-field-help" id="analysis-source-help">Tab inserts four spaces. Your code is analyzed statically and is not run.</p>
          )}
          <div aria-live="polite" className="analysis-source-footer" id="analysis-source-metrics">
            <span>{validation.characterCount.toLocaleString()} characters</span>
            <span>{validation.sourceBytes.toLocaleString()} / {MAX_SOURCE_BYTES.toLocaleString()} bytes</span>
            <span>{validation.sourceLines.toLocaleString()} / {MAX_SOURCE_LINES.toLocaleString()} lines</span>
          </div>
        </section>

        {submissionError && (
          <div className="analysis-error-banner">
            <AlertCircle aria-hidden="true" size={18} />
            <p role="alert">{submissionError}</p>
            {submissionError.includes("Reload the app") && (
              <button className="analysis-inline-action" onClick={() => window.location.reload()} type="button">
                <RefreshCw size={14} /> Reload
              </button>
            )}
          </div>
        )}

        <div className="analysis-submit-row">
          <div className="analysis-retention-note"><LockKeyhole size={14} /><span>Raw source is not retained with completed results.</span></div>
          <Button
            className="analysis-submit-button"
            disabled={isSubmitting}
            leadingIcon={isSubmitting ? <LoaderCircle aria-hidden="true" className="analysis-spinner" size={16} /> : <FileCode2 aria-hidden="true" size={16} />}
            trailingIcon={!isSubmitting && <ArrowRight aria-hidden="true" size={15} />}
            type="submit"
            variant="primary"
          >
            {isSubmitting ? "Analyzing…" : "Analyze Python"}
          </Button>
        </div>
        {isSubmitting && (
          <p aria-live="polite" className="analysis-loading-message" role="status">
            Inspecting source with Python AST and Ruff. This usually takes a few seconds.
          </p>
        )}
      </form>

      {analysisResponse && (
        <section aria-labelledby="analysis-success-title" className="analysis-success-panel">
          <p className="sr-only" aria-live="polite" role="status">
            Analysis complete. {analysisResponse.filename}. {analysisResponse.findings.length} {analysisResponse.findings.length === 1 ? "finding" : "findings"} returned.
          </p>
          <span className="analysis-success-icon"><CheckCircle2 aria-hidden="true" size={19} /></span>
          <div className="analysis-success-copy">
            <p className="eyebrow">ANALYSIS COMPLETE</p>
            <h2 id="analysis-success-title">{analysisResponse.filename}</h2>
            <p>
              {analysisResponse.findings.length} {analysisResponse.findings.length === 1 ? "finding" : "findings"} returned.
              {analysisResponse.findings_truncated ? " The result was shortened to fit the response limit." : ""}
            </p>
          </div>
          <button className="analysis-results-action" onClick={() => navigate("/app/results")} type="button">
            View findings <ArrowRight aria-hidden="true" size={15} />
          </button>
        </section>
      )}

      <div className="analysis-method-note"><span><ShieldCheck size={16} /></span><p><strong>Static analysis only</strong><br />Python code is parsed and linted. It is never executed, and AI assistance stays off.</p></div>
    </div>
  );
}
