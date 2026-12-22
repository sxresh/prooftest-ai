import { useEffect, useState } from "react";
import { ArrowLeft, Clock3, FileCode2 } from "lucide-react";
import { Link, useNavigate, useParams } from "react-router";
import { AnalysisResultsPage } from "./AnalysisResultsPage";
import { analysisDetailErrorMessage, loadAnalysisDetail, type AnalysisDetailResult } from "../lib/analysisDetail";

export function AnalysisDetailPage() {
  const { analysisId } = useParams();
  const navigate = useNavigate();
  const [result, setResult] = useState<AnalysisDetailResult | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    setResult(null);
    void loadAnalysisDetail(analysisId).then((next) => {
      if (!active) return;
      if (next.status === "unauthenticated") {
        navigate("/login", { replace: true, state: { reason: "session" } });
        return;
      }
      setResult(next);
    });
    return () => { active = false; };
  }, [analysisId, attempt, navigate]);

  if (result?.status === "loaded") {
    return <AnalysisResultsPage response={result.response} showHistoryLink />;
  }

  const status = result?.status;
  return (
    <div className="analysis-results-page">
      <div className="analysis-page-heading">
        <div><p className="eyebrow">SAVED ANALYSIS</p><h1>{status === "invalid_id" ? "Invalid analysis link" : "Analysis detail"}</h1>
          <p>Persistent results are retrieved securely from your analysis history.</p></div>
        <Link className="results-new-analysis" to="/app/history"><ArrowLeft size={16} /> Back to history</Link>
      </div>
      {!result ? (
        <section className="results-unavailable" role="status" aria-live="polite" aria-busy="true">
          <span className="results-state-icon"><Clock3 size={19} /></span><div><h2>Loading saved analysis</h2><p>Retrieving the analysis report…</p></div>
        </section>
      ) : (
        <section className="results-unavailable" role="alert">
          <span className="results-state-icon"><FileCode2 size={19} /></span><div><h2>{status === "not_found" ? "Analysis not found" : status === "unavailable" ? "Service unavailable" : status === "invalid_id" ? "Invalid analysis ID" : "Unable to load analysis"}</h2><p>{analysisDetailErrorMessage(status ?? "error")}</p>
            {status !== "invalid_id" && <button className="history-secondary-button" onClick={() => { setResult(null); setAttempt((value) => value + 1); }} type="button">Retry</button>}
            <Link className="button button-plum" to="/app/history"><ArrowLeft size={16} /> Back to history</Link>
          </div>
        </section>
      )}
    </div>
  );
}
