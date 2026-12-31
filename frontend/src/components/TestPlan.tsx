import { useMemo, useState } from "react";
import { compareText, generateCases } from "../lib/testPlan";
import { saveReportBlob } from "../lib/reportDownloads";

export function TestPlan({
  brief,
  source,
  draft,
}: {
  brief: string;
  source: string;
  draft: string;
}) {
  const [cases, setCases] = useState(() => generateCases(brief, source));
  const checks = useMemo(
    () => compareText(brief, source, draft),
    [brief, source, draft],
  );
  const [failed, setFailed] = useState(false);
  function download() {
    setFailed(false);
    try {
      const plan = {
        version: 1,
        execution: "not_run",
        cases,
        textChecks: checks,
      };
      saveReportBlob(
        new Blob([JSON.stringify(plan, null, 2)], { type: "application/json" }),
        "test-cases.json",
      );
    } catch {
      setFailed(true);
    }
  }
  return (
    <details className="test-plan">
      <summary>
        Test plan · {cases.length} proposed cases · {checks.length} text checks
      </summary>
      <p>
        Generated locally. Review inputs and expected results before testing.
        The plan itself does not run code. Export includes requirement text and
        your edits.
      </p>
      {checks.map((row, i) => (
        <p key={i}>
          <strong>{row.requirement}</strong> · Original: {row.original} → Draft:{" "}
          {row.draft}
        </p>
      ))}
      {cases.map((row, i) => (
        <fieldset key={i}>
          <legend>
            {i + 1} · {row.kind} · {row.requirement}
          </legend>
          {(["input", "expected"] as const).map((field) => (
            <label key={field}>
              {field === "input" ? "Input" : "Expected result"}
              <input
                value={row[field]}
                maxLength={2000}
                onChange={(e) => {
                  const value = e.target.value;
                  setCases((prev) =>
                    prev.map((item, j) =>
                      i === j ? { ...item, [field]: value } : item,
                    ),
                  );
                }}
              />
            </label>
          ))}
        </fieldset>
      ))}
      <button className="studio-toggle" onClick={download}>
        Download test plan JSON
      </button>
      {failed && <p role="alert">Could not download the test plan.</p>}
    </details>
  );
}
