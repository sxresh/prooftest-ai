import { repairPython, withSandboxAdmission, type Progress } from "../lib/autoRepair";
import { useState, useLayoutEffect, useRef } from "react";
import {
  ApiRequestError,
  runPythonTests,
  type PythonOutcome,
} from "../lib/api";
import { saveReportBlob } from "../lib/reportDownloads";

export function PythonVerification({
  onPdf,
  extension = "py", label = "Python",
  analysisId,
  csrf,
  draft,
  requirements = "",
  examples,
}: {
  onPdf?: (code:string,score:string)=>void;
  extension?: string; label?: string;
  analysisId: string;
  csrf: string;
  draft: string;
  requirements?: string;
  examples: { input: string; expected: string }[];
}) {
  const [rows, setRows] = useState(() =>
    examples.length
      ? examples
          .slice(0, 5)
          .map((x) => ({ stdin: x.input, expected: x.expected }))
      : [{ stdin: "", expected: "" }],
  );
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
    setConsent(false);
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
  function update(next: typeof rows) {
    setRows(next);
    setAuto(false);
    setProgress(null);
    setConsent(false);
    setResults([]);
    setError("");
  }
  async function run() {
    if (!consent || running) return;
    setRunning(true);
    stopped.current = false;
    setProgress(null);
    setAuto(false);
    setConsent(false);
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
          undefined, extension, setWaiting, approvedBrief === requirements ? requirements : "",
        );
      }
    } catch (e) {
      if (submitted === version.current)
        setError(
          e instanceof ApiRequestError ? e.message : "Verification failed.",
        );
    } finally {
      setWaiting("");
      setRunning(false);
      setRepairing(false);
    }
  }
  const passed = results.filter((r) => r.status === "passed").length;
  const oversize = new TextEncoder().encode(draft).length > 32768;
  return (
    <section className="python-tests" aria-label={label+" verification"}>
      <h3>{label} verification · isolated tests</h3>
      <p>Read from stdin and print the expected output. {extension==="java" && "Use class Main."} {extension==="ts" && "Use CommonJS and require for Node input."}</p>
      <p>
        Review the current draft and confirm each case below. Each runs in a
        fresh container with networking disabled. Use trusted samples only. Never enter secrets.
        No packages, project files or network.
      </p>
      <p>
        Enter literal stdin and expected stdout. Blank fields mean empty text.
        Spaces matter. One final newline is optional. Up to five original input
        =&gt; output examples prefill this separate list. Test plan edits are
        not copied.
      </p>
      {rows.map((row, i) => (
        <fieldset disabled={running} key={i}>
          <legend>Case {i + 1}</legend>
          {(["stdin", "expected"] as const).map((field) => (
            <label key={field}>
              {field === "stdin" ? "Standard input" : "Expected stdout"}
              <textarea
                rows={2}
                maxLength={2000}
                value={row[field]}
                onChange={(e) =>
                  update(
                    rows.map((r, j) =>
                      i === j ? { ...r, [field]: e.target.value } : r,
                    ),
                  )
                }
              />
            </label>
          ))}
          {rows.length > 1 && (
            <button
              type="button"
              className="studio-toggle"
              onClick={() => update(rows.filter((_, j) => i !== j))}
            >
              Remove case {i + 1}
            </button>
          )}
        </fieldset>
      ))}
      <button
        type="button"
        className="studio-toggle"
        disabled={running || rows.length >= 5}
        onClick={() => update([...rows, { stdin: "", expected: "" }])}
      >
        Add test case
      </button>
      <label>
        <input
          type="checkbox"
          disabled={running}
          checked={consent}
          onChange={(e) => setConsent(e.target.checked)}
        />{" "}
        I reviewed this {label} draft and authorize execution on the configured sandbox worker for these{" "}
        {rows.length} cases.
      </label>
      <label>
        <input
          type="checkbox"
          disabled={running}
          checked={auto}
          onChange={(e) => { setAuto(e.target.checked); setApprovedBrief(""); }}
        />{" "}
        Auto-repair failed cases with Gemini (optional). I am 18+ and agree to
        share the draft, findings, test inputs, expected outputs and pass/fail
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
      <p>
        The worker receives source and test input. With Modal enabled, both are sent to Modal for processing. Use only non-sensitive samples. Google may use free-tier data for
        training. Each attempt saves a static report and uses AI quota.
        Generated Python programs cannot use imports. The original draft stays
        unchanged.
      </p>
      {oversize && (
        <p role="alert">{label} verification supports drafts up to 32 KiB.</p>
      )}
      <div className="pt-tools">
        <button
          className="pt-primary"
          disabled={running || !consent || oversize || !draft.trim()}
          onClick={run}
        >
          {running ? (waiting ? "Queued" : "Running isolated tests…") : "Run "+label+" tests"}
        </button>
      </div>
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
            Repair history · Original {baseline}/{rows.length}
          </h4>
          <p role="status">{progress.message}</p>
          {progress.rounds.map((r) => (
            <details key={r.round}>
              <summary>
                Attempt {r.round} · {r.decision}{" "}
                {r.passed !== undefined && " · " + r.passed + "/" + rows.length}
              </summary>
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
            Results below refer to this version. Editing clears current results.
            Download the best version before leaving.
          </p>
        </section>
      )}
      {error && <p role="alert">{error}</p>}
      {results.length > 0 && (
        <div role="status">
          <strong>
            {passed} of {results.length} cases passed
          </strong>
          {results.map((r, i) => (
            <article key={i}>
              Case {i + 1} · {r.status.replaceAll("_", " ")}
              {r.stdout !== undefined && (
                <pre>Actual stdout: {JSON.stringify(r.stdout)}</pre>
              )}
            </article>
          ))}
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
                        rounds: progress?.rounds ?? [],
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
