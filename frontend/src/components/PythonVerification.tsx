import { repairPython, withSandboxAdmission, type Progress } from "../lib/autoRepair";
import { useMemo, useState, useLayoutEffect, useRef } from "react";
import {
  ApiRequestError,
  runPythonTests,
  type PythonOutcome,
} from "../lib/api";
import { saveReportBlob } from "../lib/reportDownloads";

import {buildPlan, behaviorRules, describeFailure, emptyRow, evidence, planWarning, type Evidence} from "../lib/verification";
import { compareText } from "../lib/testPlan";

import {testLabel} from "../lib/checkModes";

export type TestSummary = {
  summary:string;
  evidence:Evidence; before:Evidence; running:boolean; activity:string; count:number; passed:number; total:number;
  code:string; improved:boolean; baseline:number; extension:string;
};
export function PythonVerification({
  source, onSummary,
  onPdf,
  extension = "py", label = "Python",
  analysisId,
  csrf,
  draft,
  requirements = "",
}: {
  onPdf?: (code:string,score:string)=>void;
  extension?: string; label?: string;
  analysisId: string;
  csrf: string;
  draft: string;
  requirements?: string;
  source:string; onSummary:(summary:TestSummary)=>void;
}) {
  const [plan,setPlan]=useState(()=>buildPlan(requirements,source));
  const rules=useMemo(()=>behaviorRules(requirements),[requirements]);
  const warning=planWarning(plan);
  const [initial,setInitial]=useState<PythonOutcome[]>([]);
  const [initialDigest,setInitialDigest]=useState("");
  const caseNumbers=plan.flatMap((row,i)=>row.selected?[i+1]:[]);
  const rows=plan.filter(c=>c.selected).map(({stdin,expected})=>({stdin,expected}));
  const [consent, setConsent] = useState(false);
  const [waiting, setWaiting] = useState("");
  const [running, setRunning] = useState(false);
  const [results, setResults] = useState<PythonOutcome[]>([]);
  const version = useRef(0);
  const [approvedBrief, setApprovedBrief] = useState("");
  const [auto, setAuto] = useState(false);
  const [progress, setProgress] = useState<Progress | null>(null);
  const [saved, setSaved] = useState<{
    code: string;
    digest: string;
    score: string;
  } | null>(null);
  const [baseline, setBaseline] = useState(0);
  const [repairing, setRepairing] = useState(false);
  const stopped = useRef(false);
  const [digest, setDigest] = useState("");
  useLayoutEffect(() => {
    version.current++;
    setApprovedBrief("");
    setConsent(false);
    setInitial([]);
    setInitialDigest("");
    setResults([]);
    setError("");
    setDigest("");
    setAuto(false);
    setProgress(null);
    return () => {
      version.current++;
    };
  }, [draft]);
  const [error, setError] = useState("");
  function update(next: typeof plan) {
    setPlan(next);
    setApprovedBrief("");
    setDigest("");
    setAuto(false);
    setProgress(null);
    setConsent(false);
    setInitial([]);
    setInitialDigest("");
    setResults([]);
    setError("");
  }
  async function run() {
    if (warning || !consent || running || !rows.length || rows.length>5) return;
    setRunning(true);
    stopped.current = false;
    setProgress(null);
    setApprovedBrief("");
    setAuto(false);
    setConsent(false);
    setInitial([]);
    setInitialDigest("");
    setResults([]);
    setError("");
    const submitted = version.current;
    try {
      const answer = await withSandboxAdmission(
        () => runPythonTests(analysisId, csrf, draft, rows, false,
          () => submitted === version.current && !stopped.current, setWaiting),
        () => submitted === version.current && !stopped.current,
        setWaiting,
      );
      setWaiting("");
      if (!answer || submitted !== version.current) return;
      setInitial(answer.results);
      setInitialDigest(answer.draft_sha256);
      setDigest(answer.draft_sha256);
      setResults(answer.results);
      const count = answer.results.filter((r) => r.status === "passed").length;
      setBaseline(count);
      if (auto && count < rows.length && !stopped.current) {
        setRepairing(true);
        await repairPython(
          {
            code: draft,
            results: answer.results,
            digest: answer.draft_sha256,
            round: 0,
          },
          rows,
          analysisId,
          csrf,
          (state) => {
            if (state.best.round > 0) {
              const score =
                state.best.results.filter((r) => r.status === "passed").length +
                "/" +
                rows.length;
              setSaved({
                code: state.best.code,
                digest: state.best.digest,
                score,
              });
            }
            setProgress(state);
            setResults(state.best.results);
            setDigest(state.best.digest);
          },
          () => version.current === submitted && !stopped.current,
          undefined, extension, setWaiting, approvedBrief === requirements ? requirements : "", requirements,caseNumbers,
        );
      }
    } catch (e) {
      if (submitted === version.current)
        setError(
          e instanceof ApiRequestError && e.code === "sandbox_unavailable"
            ? "Tests could not finish. No verified result. Keep this draft open and retry later. You can still review the static checks."
            : e instanceof ApiRequestError ? e.message : "Verification failed.",
        );
    } finally {
      setWaiting("");
      setRunning(false);
      setRepairing(false);
    }
  }
  const passed = results.filter((r) => r.status === "passed").length;
  const oversize = new TextEncoder().encode(draft).length > 32768;
  const tested = progress?.best.code ?? draft;
  const report=useMemo(()=>evidence(requirements,source,tested,plan,results),[requirements,source,tested,plan,results]);
  const before=useMemo(()=>evidence(requirements,source,draft,plan,initial),[requirements,source,draft,plan,initial]);
  const activity=waiting || (repairing ? progress?.message || "Preparing a fix…" : "Running tests…");
  useLayoutEffect(()=>{
    onSummary({summary:testLabel(results.map(r=>r.status),rows.length),evidence:report,before,running,activity,count:rows.length,passed,total:results.length,code:tested,
      improved:!!progress?.best.round,baseline,extension});
  },[onSummary,results,report,before,running,activity,rows.length,passed,results.length,tested,progress,baseline,extension]);
  return (
    <section className="python-tests" aria-label={label+" verification"}>
      <div className="case-heading">
        <p>Review the expected output for each selected input. Static findings are separate from these test results.</p>
        <h3>Test cases · {rows.length} selected</h3>
        <button type="button" className="studio-toggle" onClick={()=>document.getElementById("test-options")?.focus()}>Go to run options ↓</button>
      </div>
      <p>Choose up to five. Review inputs and expected outputs before running. Unchecked suggestions will not run.</p>
      <p>{progress?.best.round?"Showing the best updated code. A new run starts from your working copy.":draft===source?"Using the original code.":"Using the edited code."} {extension==="java" && "Use class Main."} {extension==="ts" && "Use CommonJS and require for Node input."}</p>
      {rules.length>0 && <p>Link each example to the rule it checks. Review suggested links before running. Add a custom test for any missing rule.</p>}
      {plan.map((row,i)=>{
        const index=plan.slice(0,i).filter(c=>c.selected).length;
        const outcome=row.selected?results[index]:undefined;
        const edit=(patch:Partial<typeof row>)=>update(plan.map((c,j)=>j===i?{...c,...patch}:c));
        return <fieldset disabled={running} key={i} className="case-row">
          <legend><label><input type="checkbox" checked={row.selected} disabled={!row.selected&&rows.length>=5}
            onChange={e=>edit({selected:e.target.checked})}/> Case {i+1} · {row.kind}</label></legend>
          {!rules.length && row.note && row.kind!=="Example" && <small>{row.note}</small>}
          {rules.length>0 && <label className="rule-select">Requirement
            <select value={row.rule} onChange={e=>edit({rule:e.target.value})}>
              <option value="">Standalone example</option>
              {rules.map((rule,j)=><option key={rule} value={rule}>{j+1}. {rule}</option>)}
            </select>
          </label>}
          <div className="case-grid">
            {(["stdin","expected"] as const).map(field=><label key={field}>
              {field==="stdin"?"Input":"Expected output"}
              <textarea rows={2} maxLength={2000} value={row[field]} placeholder={row.selected?"Empty text":"Enter a value"}
                onChange={e=>edit({[field]:e.target.value,allowEmpty:false})}/>
            </label>)}
            <div>Actual output <strong data-outcome={outcome?.status}>{outcome?.status==="mismatch"?"Failed":outcome?.status.replaceAll("_"," ") || (running&&row.selected?"Pending":"Not run")}</strong>
              <pre>{outcome?.stdout===undefined?"—":outcome.stdout===""?"(empty)":outcome.stdout}</pre></div>
          </div>
          {!row.expected && <label><input type="checkbox" checked={row.allowEmpty} onChange={e=>edit({allowEmpty:e.target.checked})}/> I expect no output</label>}
          {outcome && outcome.status!=="passed" && <aside className="failure-proof">
            <strong>{outcome.status==="mismatch"?"Output did not match":"Test could not finish"}</strong>
            <p>{describeFailure(outcome,row.expected)}</p>
            <details><summary>Show exact values</summary><pre>{JSON.stringify({input:row.stdin,expected:row.expected,actual:outcome.stdout??null},null,2)}</pre></details>
          </aside>}
          {outcome && !!progress?.best.round && initial[index]?.status==="passed" && outcome.status==="mismatch" &&
            <p role="status">Regression detected. This case passed before the change.</p>}
          {outcome && !!progress?.best.round && initial[index] && <p className="before-output">Before: {initial[index].status} {JSON.stringify(initial[index].stdout)} → Now: {outcome.status}</p>}
          {plan.length>1 && <button type="button" className="studio-toggle" onClick={()=>update(plan.filter((_,j)=>i!==j))}>Remove case {i+1}</button>}
        </fieldset>
      })}
      <div className="pt-tools">
        <button type="button" className="studio-toggle" disabled={running||rows.length>=5} onClick={()=>update([...plan,{...emptyRow}])}>Add test case</button>
        <button className="studio-toggle" onClick={()=>saveReportBlob(new Blob([JSON.stringify({version:2,cases:rows,textChecks:compareText(requirements,source,draft)},null,2)],{type:"application/json"}),"test-cases.json")} disabled={!rows.length}>Download selected tests</button>
      </div>
      <h3 id="test-options" tabIndex={-1}>Run options</h3>
      {warning && <p role="alert">{warning}</p>}
      {!rows.length && <p role="status">Select at least one case above to continue.</p>}
      <p>Blank input means empty text. Spaces matter. One final newline is optional. Use standard input and printed output. No external packages, files or network.</p>
      <p>The sandbox receives code and inputs. Modal processes them when enabled. Never include secrets.</p>
      <label>
        <input
          type="checkbox"
          disabled={running||!rows.length}
          checked={consent}
          onChange={(e) => setConsent(e.target.checked)}
        />{" "}
        I reviewed this {label} code and agree to run it in a secure sandbox for these{" "}
        {rows.length} cases.
      </label>
      <label>
        <input
          type="checkbox"
          disabled={running}
          checked={auto}
          onChange={(e) => { setAuto(e.target.checked); setApprovedBrief(""); }}
        />{" "}
        Auto-repair failed cases with Gemini (optional). Google may use data for training. I am 18+ and agree to
        share the code, findings, test inputs, expected outputs and pass/fail
        statuses with Google and automatically run up to three proposed
        corrections on the sandbox worker.
      </label>
      {auto && requirements.trim() && (
        <label>
          <input type="checkbox" disabled={running}
            checked={approvedBrief === requirements}
            onChange={(e) => setApprovedBrief(e.target.checked ? requirements : "")} />
          Also share my requirements with Google for automatic repair.
        </label>
      )}
      {auto && <p>
        Each attempt saves a static report and uses AI quota.
        {extension==="py" && "Generated Python programs cannot use imports."} The original code stays
        unchanged.
      </p>}
      {oversize && (
        <p role="alert">{label} testing supports files up to 32 KiB.</p>
      )}
      <div className="pt-tools">
        <button
          className="pt-primary"
          disabled={running || !!warning || !rows.length || !consent || oversize || !draft.trim()}
          onClick={run}
        >
          {running ? (waiting ? "Queued" : "Running tests…") : "Run "+label+" tests"}
        </button>
      </div>
      {running && !waiting && <p role="status" className="busy-text">{activity}</p>}
      {running && waiting && (
        <div className="pt-tools">
          <span role="status">{waiting}</span>
          <button type="button" className="studio-toggle" onClick={() => {
            stopped.current = true;
            setWaiting("");
            setError("Stopped waiting. No further tests will be submitted.");
          }}>Cancel wait</button>
        </div>
      )}
      {saved && saved.digest !== progress?.best.digest && (
        <aside className="repair-log">
          <p>
            Previous repair · {saved.score} on its original tests. Available
            until you leave this result or another repair improves its own
            baseline.
          </p>
          <button
            className="studio-toggle"
            onClick={() =>
              saveReportBlob(
                new Blob([saved.code], { type: "text/plain" }),
                extension==="java"?"Main.java":"previous-repair."+extension,
              )
            }
          >
            Download previous repair
          </button>
        </aside>
      )}
      {repairing && (
        <button
          className="studio-toggle"
          onClick={() => {
            stopped.current = true;
            setProgress((p) =>
              p
                ? {
                    ...p,
                    message: "Stopped. An in-flight request may still finish.",
                  }
                : p,
            );
          }}
        >
          Stop further repairs
        </button>
      )}
      {progress && (
        <section className="repair-log">
          <h4>
            Fix attempts · Before {baseline}/{rows.length}
          </h4>
          <p role="status">{progress.message}</p>
          {progress.rounds.map((r) => (
            <details key={r.round}>
              <summary>
                Attempt {r.round} · {r.decision}{" "}
                {r.passed !== undefined && " · " + r.passed + "/" + rows.length}
              </summary>
              {!!r.brokenTextRules?.length && <p className="failure-proof">Kept the previous version. Text rules that broke: {r.brokenTextRules.join(", ")}</p>}
              {r.regressions?.length ? <p className="failure-proof">Kept the previous version. Previously passing cases that broke: {r.regressions.map(n=>caseNumbers[n-1]).join(", ")}.</p>:null}
              {!!r.fixed?.length && <p>New passes in this attempt: {r.fixed.map(n=>caseNumbers[n-1]).join(", ")}.</p>}
              {r.explanation}
            </details>
          ))}
          <h4>
            Best tested version ·{" "}
            {progress.best.round
              ? "Attempt " + progress.best.round
              : "Original"}
          </h4>
          <pre>{progress.best.code}</pre>
          <button
            className="studio-toggle"
            onClick={() =>
              saveReportBlob(
                new Blob([progress.best.code], { type: "text/plain" }),
                extension==="java"?"Main.java":"best-tested."+extension,
              )
            }
          >
            Download best tested {label}
          </button>
          {onPdf && <button className="studio-toggle" onClick={()=>onPdf(progress.best.code,passed+"/"+rows.length)}>Download tested PDF</button>}
          <p>
            Test results refer to this version. Editing clears current results.
            Download the best version before leaving.
          </p>
        </section>
      )}
      {error && <p role="alert">{error}</p>}
      {results.length > 0 && (
        <div role="status">
          <p>The verification file includes inputs, outputs and requirement text. Keep it private.</p>
          <strong>
            {passed} of {results.length} cases passed
          </strong>
          <button
            className="studio-toggle"
            onClick={() =>
              saveReportBlob(
                new Blob(
                  [
                    JSON.stringify(
                      {
                        analysisId, language: label, extension,
                        draft_sha256: digest,
                        best_round: progress?.best.round ?? 0,
                        baseline_passed: baseline,
                        baseline_digest: initialDigest, baseline_results:initial,
                        case_numbers:caseNumbers,
                        requirement_evidence:report, before_requirements:before.rules,
                        rounds: progress?.rounds.map(r=>({...r,regressions:r.regressions?.map(n=>caseNumbers[n-1]),fixed:r.fixed?.map(n=>caseNumbers[n-1])})) ?? [],
                        cases: rows,
                        results,
                      },
                      null,
                      2,
                    ),
                  ],
                  { type: "application/json" },
                ),
                label.toLowerCase().replace("++","pp")+"-verification.json",
              )
            }
          >
            Download verification JSON
          </button>
        </div>
      )}
    </section>
  );
}
