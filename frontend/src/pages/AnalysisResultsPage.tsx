import { Steps } from "../components/Guide";
import {RequirementEvidence, SourceEvidence} from "../components/Evidence";
import {traceRequirements} from "../lib/requirements";
import type {TestSummary} from "../components/PythonVerification";
import {RepairPanel} from "../components/RepairPanel";
import {language,explain} from "../lib/repairs";
import { AlertTriangle, ArrowLeft, Braces, Check, Clock3, Code2, FileCode2, FileText, ShieldAlert } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { supportsTestPlan } from "../lib/checkModes";
import { Link, useLocation } from "react-router";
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
  const location=useLocation();
  const [tab,select]=useState(()=>!showHistoryLink && location.state?.reviewTests===true ? "Tests" : "Overview");
  const [test,onSummary]=useState<TestSummary|null>(null);
  const { projectTitle,analysisResponse: inMemoryResponse,original,requirements,project } = useAnalysisResult();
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
    pageHeadingRef.current?.focus({preventScroll:true});
    pageHeadingRef.current?.closest(".analysis-results-page")?.scrollIntoView({block:"start"});
  }, []);

  const summaryRef=useRef<HTMLElement>(null);
  useEffect(()=>{
    if(test && !test.running && test.total){
      summaryRef.current?.scrollIntoView({block:"nearest"});
    }
  },[test?.running,test?.total]);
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
  const active=analysisResponse.analysis_id===inMemoryResponse?.analysis_id && !!original;
  const notes=requirements.split("\n").filter(line=>!line.includes("=>")).join("\n");
  const canRun=active && supportsTestPlan(analysisResponse.filename);
  const preview=import.meta.env.MODE==="static-preview";
  const tabs=["Overview","Problems",...(canRun?["Tests"]:[]),...(active?["Code",...(!preview?["Fix"]:[])]:[]),"Report"];
  const tests=active?test:null;
  const complete=!!tests?.total && !tests.running;
  const allPassed=complete && tests?.passed===tests?.total && tests?.count===tests?.total;
  const partial=findingsTruncated || (language(analysisResponse.filename)==="Python" && analysisResponse.ruff_status!=="completed");
  const next=counts.all?"Problems":canRun?"Tests":active?"Code":"Report";
  const title=active&&projectTitle?projectTitle:analysisResponse.filename;

  return (
    <div className="analysis-results-page">
      <Steps current={tab==="Report" || tab==="Tests" ? 3 : tab==="Code" || tab==="Fix" ? 2 : 1}/>
      <div className="analysis-page-heading results-page-heading">
        <div>
          <p className="eyebrow">{showHistoryLink ? "SAVED ANALYSIS" : "ANALYSIS RESULTS"}</p>
          <h1 ref={pageHeadingRef} tabIndex={-1}>{title}</h1>
          <p>{title!==analysisResponse.filename && analysisResponse.filename+" · "}{language(analysisResponse.filename)} · {showHistoryLink?"Saved code check":"Current session"}</p>
        </div>
        <div className="results-header-actions">
          {showHistoryLink && <Link className="results-new-analysis" to="/app/history"><ArrowLeft aria-hidden="true" size={16} /> Back to history</Link>}
          <Link className="results-new-analysis" to="/app/new-analysis"><FileCode2 aria-hidden="true" size={16} /> New analysis</Link>
        </div>
      </div>

      <p className="eyebrow">{tab==="Report"?"4 · Results":tab==="Fix"||tab==="Code"?"3 · Fixes":tab==="Tests"?tests?.running?"Running tests":complete?"Test results":"Review test cases":"2 · Issues"}</p>
      <section ref={summaryRef} className="outcome-strip" aria-label="Check and test summary">
        <div><span>Static analysis · Original code</span><strong>{counts.all} {counts.all===1?"issue":"issues"} reported{partial?" · Partial check":""}</strong></div>
        <div aria-live="polite"><span>{tests?.improved?"Updated code":"Test results"}</span>
          <strong className={allPassed?"pass-text":complete?"fail-text":tests?.running?"busy-text":""}>{tests?.running?tests.activity:complete?tests!.summary:active?"Not run": "No test data saved"}</strong>
          {complete && tests?.improved && <small>Before: {tests.baseline}/{tests.total} passed</small>}
        </div>
        {complete && tests && <button className="work-primary" onClick={()=>saveReportBlob(new Blob([tests.code],{type:"text/plain;charset=utf-8"}),tests.extension==="java"?"Main.java":"best-tested."+tests.extension)}>
          {tests.improved&&allPassed?"Download fixed code":"Download tested code"}</button>}
        {!complete && <button className="work-primary" onClick={()=>{if(tab==="Tests"&&document.getElementById("test-options"))document.getElementById("test-options")?.focus();else select(tests?.running?"Tests":tab===next?"Overview":next)}}>
          {tests?.running&&tab!=="Tests"?"View progress":tab==="Tests"&&!preview?"Run options ↓":tab===next?"Overview":next==="Tests"?"Review tests":next==="Problems"?"Review issues":next==="Report"?"Download report":"Review code"}</button>}
      </section>
      <nav className="work-nav" aria-label="Result sections">{tabs.map(name=>
        <button key={name} type="button" aria-pressed={name===tab} onClick={()=>select(name)}>{name}{name==="Problems"?" ("+counts.all+")":name==="Tests"&&tests?" ("+tests.count+")":""}</button>)}</nav>
      {tab==="Overview" && <section className="overview-card">
        <h2>{tests?.running?"Testing in progress":allPassed?"All selected tests passed":complete?"Review failed or incomplete tests":counts.all?"What needs attention":partial?"The check was incomplete":"No issues found in the code check"}</h2>
        <p>{complete?"These results cover only the selected inputs and expected outputs.":active?"The code check looks for common issues without executing your program.":"This report covers the original code check. Source and test results are not stored here."}</p>
        {complete && !allPassed && <button className="issue-link" onClick={()=>select("Tests")}><span>{Math.max(tests!.total,tests!.count)-tests!.passed} tests need attention · Compare expected and actual output</span><small>View evidence →</small></button>}
        {analysisResponse.findings.slice().sort((a,b)=>["error","warning","info"].indexOf(a.severity)-["error","warning","info"].indexOf(b.severity)).slice(0,3).map(issue=>
          <button className="issue-link" key={issue.finding_id} onClick={()=>{setSeverityFilter("all");select("Problems")}}><span>{issue.title}</span><small>Line {issue.line_start} →</small></button>)}
        {canRun && !!tests?.count && !complete && !tests.running && <p className="test-hint">{tests.count} {tests.count===1?"example is":"examples are"} selected. Review the expected outputs before running tests.</p>}
        <div className="work-actions">
          {canRun && (complete||next!=="Tests") && <button onClick={()=>select("Tests")}>{complete?"View test results":"Choose test cases"}</button>}
          {active && !preview && !allPassed && <button onClick={()=>select("Fix")}>Get a suggested fix</button>}
          {active && <button onClick={()=>select("Report")}>Export code check</button>}
        </div>
      </section>}
      <div hidden={tab!=="Report"}>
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
              <p>Static analysis · Original code only. {canRun && "Download separate test evidence from Tests after a run."}</p>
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

      </div>
      {shouldShowTruncationWarning(findingsTruncated) && (
        <div className="results-truncation-warning" role="status">
          <AlertTriangle aria-hidden="true" size={17} />
          <p><strong>Incomplete findings list.</strong> The backend marked this result as truncated, so additional findings may not be shown.</p>
        </div>
      )}

      {analysisResponse.ruff_status === "skipped_syntax_error" && (
        <div className="results-ruff-note" role="status">
          <ShieldAlert aria-hidden="true" size={17} />
          <p>Fix the syntax error and check again to see other Python issues.</p>
        </div>
      )}

      <div hidden={tab!=="Problems"}>
      <section aria-labelledby="findings-title" className="results-findings-section">
        <div className="results-findings-heading">
          <div>
            <p className="eyebrow">STATIC ANALYSIS</p>
            <h2 id="findings-title">Problems <span>{counts.all}</span></h2>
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
            <div><h3>No issues found in this check</h3><p>This does not verify program behavior. Test results are separate.</p></div>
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
                    {active && <SourceEvidence source={original} start={finding.line_start} end={finding.line_end} column={finding.column_start}/>}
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

      </div>
      {tab==="Overview" && active && <>
        {project.length>0 && <Link className="studio-toggle" to="/app/new-analysis">Back to project · {project.length} files</Link>}
        {tests && <RequirementEvidence report={tests.evidence} before={tests.before} changed={tests.improved} openTests={()=>select("Tests")}/>}
        {!tests && notes.trim() && <section className="studio-brief">
          <p className="eyebrow">ORIGINAL CODE</p><h2>Your requirements</h2>
          <p>Matching words may include comments. Use tests to check how your program behaves.</p>
          {traceRequirements(notes,original).map(({label,status,matches},i)=>
            <article key={i}><strong>{status}</strong><span>{label}</span><small>{matches.length?"Lines "+matches.join(", "):"No matching text"}</small></article>)}
        </section>}
      </>}
      <RepairPanel tested={complete&&tests?.improved?tests.code:""} tab={tab} select={select} locked={!!tests?.running} onSummary={onSummary} requirements={analysisResponse.analysis_id===inMemoryResponse?.analysis_id?requirements:""} key={analysisResponse.analysis_id} result={analysisResponse} source={analysisResponse.analysis_id===inMemoryResponse?.analysis_id?original:""}/>
    </div>
  );
}
