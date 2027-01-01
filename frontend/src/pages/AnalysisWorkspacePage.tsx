import { Guide, Steps } from "../components/Guide";
import {discountExamples} from "../lib/workspaceExamples";
import { lazy, Suspense } from "react";

const CodeEditor = lazy(() => import("../components/CodeEditor"));
import { defaultFile, language, languages, formats } from "../lib/repairs";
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
import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";
import { useLocation, useNavigate, useOutletContext } from "react-router";
import { Button, TextInput } from "../components/ui";
import { ApiRequestError, createAnalysis, type SessionState } from "../lib/api";
import { useAnalysisResult } from "../lib/analysisResultContext";
import {
  MAX_SOURCE_BYTES,
  MAX_SOURCE_LINES,
  analysisErrorMessage,
  validateAnalysisInput,
} from "../lib/analysisWorkspace";

import {CheckPicker} from "../components/CheckPicker";
import {supportsTestPlan, type CheckMode} from "../lib/checkModes";

type AppOutletContext = { session: SessionState };

export function AnalysisWorkspacePage() {
  const { session } = useOutletContext<AppOutletContext>();
  const {
    analysisResponse,
    setAnalysisResponse,
    remember,
    project,
    setProject,
    requirements,
    original,
  } = useAnalysisResult();
  const navigate = useNavigate();
  const params = new URLSearchParams(useLocation().search);
  const sample = params.has("sample");
  const repairSample = params.get("sample")==="repair";
  const verificationSample = params.get("sample") === "verify";
  const [filename, setFilename] = useState(
    sample
      ? "discount.py"
      : project.length
        ? (analysisResponse?.filename ?? project[0].path)
        : defaultFile,
  );
  const [source, setSource] = useState(
    repairSample ? "price = int(input())\nprint(price - 10 if price >= 100 else price)\n" :
    verificationSample
      ? "price = int(input())\nprint(price - 10 if price > 100 else price)\n"
      : sample
      ? "price = 120\nif price > 100\n    print(price - 10)"
      : project.length
        ? original || project[0].text
        : "",
  );
  const [title,setTitle]=useState(repairSample?"Discount calculator":"");
  const [brief, setBrief] = useState(
    repairSample ? "99 => 99\n100 => 100\n101 => 91\n150 => 140\n500 => 490" :
    verificationSample
      ? "99 => 99\n100 => 100\n101 => 91"
      : sample
      ? "include: price - 10\nApply a discount only above 100"
      : project.length
        ? requirements
        : "",
  );
  const [plain, setPlain] = useState(typeof window === "undefined");
  const [skipped, setSkipped] = useState(0);
  const [width,setWidth]=useState(60);
  const [choice,setChoice] = useState<CheckMode>(repairSample || verificationSample ? "tests" : brief.trim() ? "rules" : "quick");
  const available = supportsTestPlan(filename) && import.meta.env.MODE !== "static-preview";
  const selected = choice === "tests" && !available ? "rules" : choice;
  const mode = selected !== "quick";
  const checks = brief.split(/\r?\n/).filter((line) => line.trim());
  const [validationAttempted, setValidationAttempted] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [submissionError, setSubmissionError] = useState<string | null>(null);
  const submittingRef = useRef(false);
  const filenameInputRef = useRef<HTMLInputElement>(null);
  const sourceInputRef = useRef<HTMLTextAreaElement>(null);
  const lineNumberRef = useRef<HTMLPreElement>(null);
  const pageHeadingRef = useRef<HTMLHeadingElement>(null);

  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    if (sample) setProject([]);
    setAnalysisResponse(null);
    pageHeadingRef.current?.focus();
    return () => {
      mounted.current = false;
    };
  }, [setAnalysisResponse, sample, setProject]);

  const validation = useMemo(
    () => validateAnalysisInput(filename, source),
    [filename, source],
  );
  const hasValidationErrors = Boolean(
    validation.filenameError || validation.sourceError,
  );
  const visibleLineCount = Math.max(
    1,
    Math.min(validation.sourceLines, MAX_SOURCE_LINES + 1),
  );
  const lineNumbers = useMemo(
    () =>
      Array.from(
        { length: visibleLineCount },
        (_value, index) => index + 1,
      ).join("\n"),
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
    if (project.length)
      setProject((files) =>
        files.map((f) => (f.path === filename ? { ...f, text: value } : f)),
      );
    clearPreviousResult();
  }

  function handleEditorScroll() {
    if (sourceInputRef.current && lineNumberRef.current) {
      lineNumberRef.current.scrollTop = sourceInputRef.current.scrollTop;
    }
  }

  function handleEditorKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key !== "i" || !event.ctrlKey) return;
    event.preventDefault();
    const editor = event.currentTarget;
    const { selectionEnd, selectionStart } = editor;
    setSource(
      (current) =>
        `${current.slice(0, selectionStart)}    ${current.slice(selectionEnd)}`,
    );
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
    if (submittingRef.current || reading) return;
    setValidationAttempted(true);
    setSubmissionError(null);

    if (selected === "rules" && !checks.length) {
      document.getElementById("brief")?.focus();
      return setSubmissionError("Enter a requirement or choose Quick check.");
    }
    if (mode && checks.length > 20)
      return setSubmissionError("Use up to 20 requirements.");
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
      if (!mounted.current) return;
      remember(
        response,
        source,
        mode ? checks.map((line) => line.trim()).join("\n") : "", title,
      );
      requestAnimationFrame(() =>
        document
          .querySelector(".analysis-success-panel")
          ?.scrollIntoView({ block: "nearest" }),
      );
    } catch (error) {
      if (!mounted.current) return;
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

  const lang = language(filename);
  const [reading, setReading] = useState(false);
  async function upload(file: File) {
    setSubmissionError(null);
    if (/\.zip$/i.test(file.name)) {
      setReading(true);
      try {
        const { readProject } = await import("../lib/projectArchive");
        const result = await readProject(file);
        if (!mounted.current) return;
        setProject(result.files);
        setSkipped(result.skipped);
        setFilename(result.files[0].path);
        setSource(result.files[0].text);
        setValidationAttempted(false);
        clearPreviousResult();
      } catch (e) {
        setSubmissionError(
          "Could not open ZIP. " +
            (e instanceof Error
              ? e.message.slice(0, 140)
              : "Check the archive."),
        );
      } finally {
        setReading(false);
      }
      return;
    }
    if (!language(file.name))
      return setSubmissionError("Choose a supported source file: " + formats);
    if (file.size > MAX_SOURCE_BYTES)
      return setSubmissionError("File exceeds 2 MiB.");
    setReading(true);
    try {
      const text = new TextDecoder("utf-8", { fatal: true }).decode(
        await file.arrayBuffer(),
      );
      if (text.includes("\0")) throw Error();
      if (!mounted.current) return;
      setProject([]);
      setSkipped(0);
      handleFilenameChange(file.name);
      setSource(text);
      setValidationAttempted(true);
    } catch {
      setSubmissionError("Choose a UTF-8 text file without binary data.");
    } finally {
      setReading(false);
    }
  }
  const filenameError = validationAttempted ? validation.filenameError : null;
  const sourceError = validationAttempted ? validation.sourceError : null;

  return (
    <div className="analysis-workspace-page">
      <Guide/>
      <Steps current={0}/>
      <div className="analysis-page-heading">
        <div>
          <h1 ref={pageHeadingRef} tabIndex={-1}>
            Check your code
          </h1>
          <p>
            Paste code or drop a file here. For a ZIP, select one file to check.
          </p>
        </div>
        <span className="analysis-private-note">
          <ShieldCheck size={16} /> Code runs only with permission
        </span>
      </div>

        <CheckPicker value={selected} available={available} python={lang==="Python"}
          busy={reading||isSubmitting} change={next=>{setChoice(next);clearPreviousResult()}}/>
      {!project.length && <label className="editor-width">Editor width
        <input type="range" min="45" max="70" value={width} onChange={event=>setWidth(Number(event.target.value))}/>
        {width}%
      </label>}
      <form
        style={{"--editor-width":width+"%"} as React.CSSProperties}
        onDragOver={e=>{if(e.dataTransfer.types.includes("Files"))e.preventDefault()}}
        onDrop={e=>{if(!e.dataTransfer.types.includes("Files"))return;e.preventDefault();if(!reading&&!isSubmitting&&e.dataTransfer.files[0])void upload(e.dataTransfer.files[0])}}
        aria-busy={isSubmitting}
        className={
          project.length ? "analysis-form has-project" : "analysis-form"
        }
        onSubmit={(event) => void handleSubmit(event)}
      >
        <div className="pt-toolbar">
          <label>
            Language{" "}
            <select
              disabled={isSubmitting || reading || !!project.length}
              value={
                Object.keys(languages).find((k) => languages[k] === lang) ?? ""
              }
              onChange={(e) =>
                handleFilenameChange(
                  (filename.replace(/\.[^./]*$/, "") || "main") +
                    "." +
                    e.target.value,
                )
              }
            >
              <option disabled value="">
                Choose language
              </option>
              {Object.entries(languages)
                .slice(0, 7)
                .map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
            </select>
          </label>
              <div className="analysis-file-field">
                <TextInput
                  ref={filenameInputRef}
                  autoComplete="off"
                  disabled={isSubmitting || reading || !!project.length}
                  error={filenameError}
                  id="analysis-filename"
                  label={(lang || "Source") + " filename"}
                  leadingIcon={<FileCode2 aria-hidden="true" size={16} />}
                  onChange={(event) => handleFilenameChange(event.target.value)}
                  value={filename}
                  wrapperClassName="analysis-filename-control"
                  className="analysis-filename-input"
                />
              </div>
          <label className="pt-upload">
            Upload file or ZIP
            <input
              type="file"
              aria-label="Upload code"
              accept={formats + ",.zip"}
              disabled={isSubmitting || reading}
              onChange={(e) => {
                const f = e.target.files?.[0];
                e.target.value = "";
                if (f) void upload(f);
              }}
            />
          </label>
          <small>
            {reading
              ? "Reading…"
              : "File up to 2 MiB · ZIP up to 8 MiB / 50 files"}
          </small>
        </div>
        <div className="studio-layout">
          {project.length > 0 && (
            <section className="studio-files">
              <strong>Project files · {project.length}</strong>
              <p>
                Only the selected file is submitted. Leaving the review
                workspace clears edits. Opening another upload replaces this
                project. {skipped > 0 && <>{skipped} skipped.</>}
              </p>
              <div>
                {project.map((f) => (
                  <button
                    type="button"
                    key={f.path}
                    aria-pressed={filename === f.path}
                    disabled={reading || isSubmitting}
                    onClick={() => {
                      setFilename(f.path);
                      setSource(f.text);
                      clearPreviousResult();
                    }}
                  >
                    {f.path}
                  </button>
                ))}
              </div>
              <button
                type="button"
                disabled={reading || isSubmitting}
                onClick={() => {
                  setProject([]);
                  setSource("");
                  setFilename(defaultFile);
                  clearPreviousResult();
                }}
              >
                Close project
              </button>
            </section>
          )}
          <div className="studio-main">
            <section
              aria-labelledby="analysis-editor-label"
              className="analysis-editor-section"
            >
              <div className="analysis-editor-heading">
                <div>
                  <h2 id="analysis-editor-label">Source code</h2>
                  {!project.length && !source && !brief && lang && <button type="button" className="sample-link"
                   disabled={isSubmitting||reading}
                   onClick={()=>{
                     const ext=Object.keys(languages).find(k=>languages[k]===lang);
                     if(!ext)return;
                     handleFilenameChange("Main."+ext);
                     handleSourceChange(discountExamples[lang]);
                     setTitle(title||"Discount calculator");
                     setBrief("Only subtract 10 when the price exceeds 100.\n99 => 99\n100 => 100\n101 => 91");
                     setChoice("rules");
                   }}>Try a {lang} example</button>}
                </div>
                <button
                  className="studio-toggle"
                  type="button"
                  aria-pressed={plain}
                  onClick={() => setPlain(!plain)}
                >
                  {plain ? "Use code editor" : "Use plain text"}
                </button>
              </div>

              {!plain ? (
                <Suspense fallback={<p role="status">Opening the editor…</p>}>
                  <CodeEditor
                    key={filename}
                    value={source}
                    lang={lang}
                    locked={isSubmitting || reading}
                    change={handleSourceChange}
                  />
                </Suspense>
              ) : (
                <div
                  className={`analysis-editor-frame${sourceError ? " has-error" : ""}`}
                >
                  <pre
                    aria-hidden="true"
                    className="analysis-line-numbers"
                    ref={lineNumberRef}
                  >
                    {lineNumbers}
                  </pre>
                  <textarea
                    ref={sourceInputRef}
                    aria-describedby={
                      sourceError
                        ? "analysis-source-error analysis-source-metrics"
                        : "analysis-source-help analysis-source-metrics"
                    }
                    aria-invalid={Boolean(sourceError)}
                    aria-label={(lang || "Source") + " source code"}
                    autoCapitalize="off"
                    autoComplete="off"
                    autoCorrect="off"
                    disabled={isSubmitting || reading}
                    onChange={(event) => handleSourceChange(event.target.value)}
                    onKeyDown={handleEditorKeyDown}
                    onScroll={handleEditorScroll}
                    placeholder={"Paste " + (lang || "source") + " source here"}
                    spellCheck={false}
                    value={source}
                    wrap="off"
                  />
                </div>
              )}
              {sourceError ? (
                <p className="analysis-field-error" id="analysis-source-error" role="alert">{sourceError}</p>
              ) : (
                <p className="analysis-field-help" id="analysis-source-help">{plain ? "Ctrl + I inserts four spaces." : "Ctrl + M toggles Tab focus."}</p>
              )}
              <div aria-live="polite" className="analysis-source-footer" id="analysis-source-metrics">
                <span>{validation.characterCount.toLocaleString()} characters</span>
                <span>{validation.sourceBytes.toLocaleString()} / {MAX_SOURCE_BYTES.toLocaleString()} bytes</span>
                <span>{validation.sourceLines.toLocaleString()} / {MAX_SOURCE_LINES.toLocaleString()} lines</span>
              </div>
            </section>
          </div>
        </div>
        <section className="studio-brief">
          <label htmlFor="project-name"><strong>Project name</strong> (optional)</label>
          <input id="project-name" maxLength={80} placeholder="e.g. Discount calculator" value={title} disabled={isSubmitting||reading} onChange={e=>{setTitle(e.target.value);clearPreviousResult()}}/>
          <small>For this session only. History uses your filename.</small>
          {mode && <>
          <div className="studio-step">
            <label htmlFor="brief">What should the code do? <span>{selected==="rules"?"Required":"Optional"}</span></label>
          </div>
          <textarea id="brief" aria-label="Requirements" rows={4} maxLength={2000} disabled={isSubmitting || reading}
            value={brief} onChange={(event) => { setBrief(event.target.value); clearPreviousResult(); }}
            placeholder={"Subtract 10 above 100.\n100 => 100\n101 => 91"}
          />
          <button className="sample-link" type="button" disabled={reading||isSubmitting||!brief.trim()||checks.length>=20||brief.length>=2000}
            onClick={()=>{setBrief(value=>value.trimEnd()+"\n");clearPreviousResult();const field=document.getElementById("brief") as HTMLTextAreaElement;field.focus();requestAnimationFrame(()=>field.setSelectionRange(field.value.length,field.value.length))}}>+ Add requirement</button>
          <small>One rule per line. Add a test with <code>input =&gt; expected output</code>.</small>
          <details className="review-options">
            <summary>Options and examples</summary>
            <p>Enter up to 20 lines. Use 120 =&gt; 110 for a test case. Use include: total or exclude: print( for exact text checks, including comments. Other lines are review notes.</p>
          </details>
          </>}
        </section>
        {submissionError && (
          <div className="analysis-error-banner">
            <AlertCircle aria-hidden="true" size={18} />
            <p role="alert">{submissionError}</p>
            {submissionError.includes("Reload the app") && (
              <button
                className="analysis-inline-action"
                onClick={() => window.location.reload()}
                type="button"
              >
                <RefreshCw size={14} /> Reload
              </button>
            )}
          </div>
        )}

        <div className="analysis-submit-row">
          <div className="analysis-retention-note">
            <LockKeyhole size={14} />
            <span>History saves reports without your source code.</span>
          </div>
          <Button
            className="analysis-submit-button"
            disabled={isSubmitting || reading}
            leadingIcon={
              isSubmitting ? (
                <LoaderCircle
                  aria-hidden="true"
                  className="analysis-spinner"
                  size={16}
                />
              ) : (
                <FileCode2 aria-hidden="true" size={16} />
              )
            }
            trailingIcon={
              !isSubmitting && <ArrowRight aria-hidden="true" size={15} />
            }
            type="submit"
            variant="primary"
          >
            {isSubmitting ? "Checking code…" : selected==="tests" ? "Check code before testing" : mode ? "Check code and rules" : "Analyze " + (lang || "code")}
          </Button>
        </div>
        {isSubmitting && (
          <p
            aria-live="polite"
            className="analysis-loading-message"
            role="status"
          >
            Checking {filename} for issues… Tests run separately.
          </p>
        )}
      </form>

      {analysisResponse && (
        <section
          aria-labelledby="analysis-success-title"
          className="analysis-success-panel"
        >
          <p className="sr-only" aria-live="polite" role="status">
            Analysis complete. {analysisResponse.filename}.{" "}
            {analysisResponse.findings.length}{" "}
            {analysisResponse.findings.length === 1 ? "issue" : "issues"}{" "}
            returned.
          </p>
          <span className="analysis-success-icon">
            <CheckCircle2 aria-hidden="true" size={19} />
          </span>
          <div className="analysis-success-copy">
            <p className="eyebrow">CODE CHECK COMPLETE</p>
            <h2 id="analysis-success-title">{analysisResponse.filename}</h2>
            <p>
              {analysisResponse.findings.length}{" "}
              {analysisResponse.findings.length === 1 ? "issue" : "issues"}{" "}
              reported. Tests have not run yet.
              {analysisResponse.findings_truncated
                ? " The result was shortened to fit the response limit."
                : ""}
            </p>
          </div>
          <button
            className="analysis-results-action"
            onClick={() => navigate("/app/results", {state:{reviewTests:selected==="tests"}})}
            type="button"
          >
            {selected==="tests"?"Review test cases":"View results"} <ArrowRight aria-hidden="true" size={15} />
          </button>
        </section>
      )}

    </div>
  );
}
