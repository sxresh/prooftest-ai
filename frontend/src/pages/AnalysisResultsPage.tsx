import {traceRequirements} from "../lib/requirements";
import {RepairPanel} from "../components/RepairPanel";
import {language,explain} from "../lib/repairs";
import { AlertTriangle, ArrowLeft, Braces, Check, Clock3, Code2, FileCode2, FileText, ShieldAlert } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";
import { Button } from "../components/ui";
import { downloadAnalysisReport, type AnalysisResponse, type ReportFormat } from "../lib/api";
import { useAnalysisResult } from "../lib/analysisResultContext";
import { isPersistedAnalysisId, saveReportBlob } from "../lib/reportDownloads";
import {
  analysisTimestamps,
  countFindings,
  findingsPresentationState,
  filterFindings,
  hasAnalysisResponse,
  isSyntaxFinding,
  ruffStatusLabel,
  shouldShowTruncationWarning,
  type SeverityFilter,
} from "../lib/analysisResults";

const severityFilters: Array<{ value: SeverityFilter; label: string }> = [
  { value: "all", label: "All" },
  { value: "error", label: "Error" },
  { value: "warning", label: "Warning" },
  { value: "info", label: "Info" },
];

const reportOptions = [
  { format: "pdf", label: "PDF", icon: FileText },
  { format: "json", label: "JSON", icon: Braces },
  { format: "sarif", label: "SARIF", icon: FileCode2 },
  { format: "html", label: "HTML", icon: Code2 },
] satisfies Array<{ format: ReportFormat; label: string; icon: typeof FileText }>;

export function ReportDownloadButton({
  format,
  label,
  icon: Icon,
  isDownloading,
  onDownload,
}: {
  format: ReportFormat;
  label: string;
  icon: typeof FileText;
  isDownloading: boolean;
  onDownload: (format: ReportFormat, label: string) => void;
}) {
  return (
    <Button
      aria-busy={isDownloading}
      aria-label={isDownloading ? `Downloading ${label} report` : `Download ${label} report`}
      className="report-download-button"
      disabled={isDownloading}
      leadingIcon={<Icon aria-hidden="true" size={15} />}
      onClick={() => onDownload(format, label)}
      variant="secondary"
    >
      {isDownloading ? "Downloading…" : label}
    </Button>
  );
}

function formatTimestamp(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}

export function AnalysisResultsPage({ response, showHistoryLink = false }: { response?: AnalysisResponse; showHistoryLink?: boolean }) {
  const { analysisResponse: inMemoryResponse,original,requirements,project } = useAnalysisResult();
  const analysisResponse = response ?? inMemoryResponse;
  const [severityFilter, setSeverityFilter] = useState<SeverityFilter>("all");
  const [downloadingFormats, setDownloadingFormats] = useState<Set<ReportFormat>>(() => new Set());
  const [downloadFeedback, setDownloadFeedback] = useState<
    { status: "success" | "error"; message: string } | null
  >(null);
  const activeDownloads = useRef<Set<ReportFormat>>(new Set());
  const pageHeadingRef = useRef<HTMLHeadingElement>(null);
  const findings = analysisResponse?.findings ?? [];
  const counts = useMemo(() => countFindings(findings), [findings]);
  const visibleFindings = useMemo(() => filterFindings(findings, severityFilter), [findings, severityFilter]);
  const findingsState = findingsPresentationState(counts.all, visibleFindings.length);

  async function handleReportDownload(format: ReportFormat, label: string) {
    const analysisId = analysisResponse?.analysis_id;
    if (!isPersistedAnalysisId(analysisId) || activeDownloads.current.has(format)) return;

    activeDownloads.current.add(format);
    setDownloadingFormats((current) => new Set(current).add(format));
    setDownloadFeedback(null);
    try {
      const report = await downloadAnalysisReport(analysisId, format);
      saveReportBlob(report.blob, report.filename);
      setDownloadFeedback({ status: "success", message: `${label} report download started.` });
    } catch {
      setDownloadFeedback({
        status: "error",
        message: `The ${label} report could not be downloaded. Please try again.`,
      });
    } finally {
      activeDownloads.current.delete(format);
      setDownloadingFormats((current) => {
        const next = new Set(current);
        next.delete(format);
        return next;
      });
    }
  }

  useEffect(() => {
    pageHeadingRef.current?.focus();
  }, []);

  if (!hasAnalysisResponse(analysisResponse)) {
    return (
      <div className="analysis-results-page">
        <div className="analysis-page-heading">
          <div>
            <p className="eyebrow">ANALYSIS RESULTS</p>
            <h1 ref={pageHeadingRef} tabIndex={-1}>Results unavailable</h1>
            <p>This result is held in memory and is no longer available, such as after a page refresh.</p>
          </div>
        </div>
        <section className="results-unavailable" aria-labelledby="results-unavailable-title">
          <span className="results-state-icon"><FileCode2 aria-hidden="true" size={20} /></span>
          <div>
            <h2 id="results-unavailable-title">Start a new analysis to see its findings</h2>
            <p>Analysis responses are not saved in browser storage. Return to the editor to submit code again.</p>
            <Link className="button button-orange" to="/app/new-analysis"><ArrowLeft aria-hidden="true" size={16} /> Return to editor</Link>
          </div>
        </section>
      </div>
    );
  }

  const findingsTruncated = analysisResponse.findings_truncated;

  return (
    <div className="analysis-results-page">
      <div className="analysis-page-heading results-page-heading">
        <div>
          <p className="eyebrow">{showHistoryLink ? "SAVED ANALYSIS" : "ANALYSIS RESULTS"}</p>
          <h1 ref={pageHeadingRef} tabIndex={-1}>{analysisResponse.filename}</h1>
          <p>Static analysis report. Static checks did not run this code. Sandbox verification is separate.</p>
        </div>
        <div className="results-header-actions">
          {showHistoryLink && <Link className="results-new-analysis" to="/app/history"><ArrowLeft aria-hidden="true" size={16} /> Back to history</Link>}
          <Link className="results-new-analysis" to="/app/new-analysis"><FileCode2 aria-hidden="true" size={16} /> New analysis</Link>
        </div>
      </div>

      <section aria-label="Analysis summary" className="results-summary">
        <div className="results-summary-main">
          <span className="results-complete-mark"><Check aria-hidden="true" size={16} /></span>
          <div><span>Analysis status</span><strong>{analysisResponse.status}</strong></div>
        </div>
        <div className="results-summary-times">
          {analysisTimestamps(analysisResponse).map(([label, value]) => (
            <div className="results-time" key={label}><Clock3 aria-hidden="true" size={14} /><span>{label}</span><time dateTime={value}>{formatTimestamp(value)}</time></div>
          ))}
        </div>
        <div className="results-ruff" data-status={analysisResponse.ruff_status}>
          <span>{language(analysisResponse.filename)==="Python"?"Ruff":"Tree-sitter"}</span>
          <strong>{language(analysisResponse.filename)==="Python"?ruffStatusLabel(analysisResponse.ruff_status):"Completed"}</strong>
          {analysisResponse.ruff_message && <p>{analysisResponse.ruff_message}</p>}
        </div>
      </section>

      {isPersistedAnalysisId(analysisResponse.analysis_id) && (
        <section aria-labelledby="report-downloads-title" className="report-downloads">
          <div className="report-downloads-heading">
            <div>
              <h2 id="report-downloads-title">Download report</h2>
              <p>Export this saved static-analysis result.</p>
            </div>
            <div className="report-download-options">
              {reportOptions.map(({ format, label, icon: Icon }) => {
                const isDownloading = downloadingFormats.has(format);
                return (
                  <ReportDownloadButton
                    format={format}
                    key={format}
                    icon={Icon}
                    isDownloading={isDownloading}
                    label={label}
                    onDownload={(selectedFormat, selectedLabel) => {
                      void handleReportDownload(selectedFormat, selectedLabel);
                    }}
                  />
                );
              })}
            </div>
          </div>
          {downloadFeedback && (
            <p
              aria-live={downloadFeedback.status === "error" ? "assertive" : "polite"}
              className={`report-download-feedback report-download-${downloadFeedback.status}`}
              role={downloadFeedback.status === "error" ? "alert" : "status"}
            >
              {downloadFeedback.message}
            </p>
          )}
        </section>
      )}

      {shouldShowTruncationWarning(findingsTruncated) && (
        <div className="results-truncation-warning" role="status">
          <AlertTriangle aria-hidden="true" size={17} />
          <p><strong>Incomplete findings list.</strong> The backend marked this result as truncated, so additional findings may not be shown.</p>
        </div>
      )}

      {analysisResponse.ruff_status === "skipped_syntax_error" && (
        <div className="results-ruff-note" role="status">
          <ShieldAlert aria-hidden="true" size={17} />
          <p>Ruff was skipped because the source contains a syntax error. The status and message above reflect the backend result.</p>
        </div>
      )}

      <section aria-labelledby="findings-title" className="results-findings-section">
        <div className="results-findings-heading">
          <div>
            <p className="eyebrow">STATIC ANALYSIS</p>
            <h2 id="findings-title">Findings <span>{counts.all}</span></h2>
          </div>
          <nav aria-label="Filter findings by severity" className="finding-filters">
            {severityFilters.map(({ value, label }) => (
              <button
                aria-pressed={severityFilter === value}
                className={severityFilter === value ? "finding-filter active" : "finding-filter"}
                key={value}
                onClick={() => setSeverityFilter(value)}
                type="button"
              >
                {label}<span>{counts[value]}</span>
              </button>
            ))}
          </nav>
        </div>

        {findingsState === "clean" ? (
          <div className="results-empty" role="status">
            <span className="results-state-icon"><Check aria-hidden="true" size={20} /></span>
            <div><h3>No findings returned</h3><p>The analysis completed and the backend returned no findings for this source.</p></div>
          </div>
        ) : findingsState === "filtered_empty" ? (
          <div className="results-filter-empty" role="status">No {severityFilter} findings in this analysis.</div>
        ) : (
          <div aria-live="polite" className="finding-list">
            {visibleFindings.map((finding) => {
              const syntaxFinding = isSyntaxFinding(finding);
              const lineRange = finding.line_start === finding.line_end
                ? `Line ${finding.line_start}`
                : `Lines ${finding.line_start}–${finding.line_end}`;
              return (
                <article className={`finding-row severity-${finding.severity}${syntaxFinding ? " finding-syntax" : ""}`} key={finding.finding_id}>
                  <div className="finding-severity"><span aria-hidden="true" className="severity-marker" /><span>{finding.severity}</span></div>
                  <div className="finding-content">
                    <div className="finding-title-line">
                      <h3>{finding.title}</h3>
                      {syntaxFinding && <span className="syntax-finding-label">Syntax error</span>}
                    </div>
                    <p className="finding-message">{finding.message}</p>
                    <details className="pt-explain"><summary>Explain &amp; show example</summary>
                      <p>{explain(finding)[0]}</p><pre>{explain(finding)[1]}</pre>
                    </details>
                    <div className="finding-metadata">
                      <code>{finding.rule_id}</code>
                      <span>{finding.origin}</span>
                      <span className="finding-location"><FileCode2 aria-hidden="true" size={13} />{finding.file_path}</span>
                      <span className="finding-source-location">{lineRange} · Column {finding.column_start}</span>
                      <code className="finding-source-code">{finding.source_location}</code>
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>

      {analysisResponse.analysis_id===inMemoryResponse?.analysis_id && <>
        {project.length>0 && <Link className="studio-toggle" to="/app/new-analysis">Back to project · {project.length} files</Link>}
        {requirements.trim() && <section className="studio-brief">
          <p className="eyebrow">ORIGINAL SOURCE · THIS TAB ONLY</p><h2>Requirement review</h2>
          <p>Exact text includes comments and strings. Suggested lines are keyword matches only. Behavior has not been tested.</p>
          {traceRequirements(requirements,original).map(({label,status,matches},i)=>
            <article key={i}><strong>{status}</strong><span>{label}</span><small>{matches.length?"Lines "+matches.join(", "):"No matching text"}</small></article>)}
        </section>}
      </>}
      <RepairPanel requirements={analysisResponse.analysis_id===inMemoryResponse?.analysis_id?requirements:""} key={analysisResponse.analysis_id} result={analysisResponse} source={analysisResponse.analysis_id===inMemoryResponse?.analysis_id?original:""}/>
    </div>
  );
}
