import { useEffect, useReducer, useRef, useState } from "react";
import { ArrowRight, Clock3, FileCode2, RefreshCw, Trash2 } from "lucide-react";
import { Link, useNavigate, useOutletContext } from "react-router";
import { deleteAnalysis, listAnalyses, type AnalysisHistoryItem, type SessionState } from "../lib/api";
import {
  analysisHistoryReducer,
  canLoadMore,
  canDeleteAnalysis,
  createAnalysisHistoryState,
  historyDateLabel,
  historyDeleteConfirmation,
  historyErrorMessage,
  isAnalysisMissingError,
  isExpiredSessionError,
} from "../lib/analysisHistory";
import { ruffStatusLabel } from "../lib/analysisResults";
import { Button, DataTable, Dialog, type DataTableColumn } from "../components/ui";

type AppContext = { session: SessionState };

function statusLabel(status: AnalysisHistoryItem["ai_status"]): string {
  if (status === "not_requested") return "Not requested";
  if (status === "completed") return "Available";
  return "Unavailable";
}

export function AnalysisHistoryPage() {
  const { session } = useOutletContext<AppContext>();
  const navigate = useNavigate();
  const [state, dispatch] = useReducer(analysisHistoryReducer, undefined, createAnalysisHistoryState);
  const [deleteTarget, setDeleteTarget] = useState<AnalysisHistoryItem | null>(null);
  const initialRequest = useRef(false);
  const moreRequest = useRef(false);
  const deleting = useRef(new Set<string>());

  useEffect(() => {
    if (initialRequest.current) return;
    initialRequest.current = true;
    void loadFirstPage();
    // This page mounts once per route entry; retries are explicit.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function handleSessionError(error: unknown): boolean {
    if (!isExpiredSessionError(error)) return false;
    navigate("/login", { replace: true, state: { reason: "session" } });
    return true;
  }

  async function loadFirstPage() {
    dispatch({ type: "load_started" });
    try {
      const response = await listAnalyses();
      dispatch({ type: "load_succeeded", response });
    } catch (error) {
      if (!handleSessionError(error)) {
        dispatch({ type: "load_failed", message: historyErrorMessage(error, "load") });
      }
    }
  }

  async function loadMore() {
    if (moreRequest.current || !canLoadMore(state)) return;
    moreRequest.current = true;
    dispatch({ type: "more_started" });
    const cursor = state.nextCursor;
    try {
      const response = await listAnalyses(undefined, cursor);
      dispatch({ type: "more_succeeded", response });
    } catch (error) {
      if (!handleSessionError(error)) {
        dispatch({ type: "more_failed", message: historyErrorMessage(error, "load") });
      }
    } finally {
      moreRequest.current = false;
    }
  }

  async function removeAnalysis(item: AnalysisHistoryItem) {
    if (session.status !== "authenticated" || deleting.current.has(item.analysis_id)) return;
    deleting.current.add(item.analysis_id);
    dispatch({ type: "delete_started", analysisId: item.analysis_id });
    try {
      await deleteAnalysis(item.analysis_id, session.csrfToken);
      dispatch({ type: "delete_succeeded", analysisId: item.analysis_id });
    } catch (error) {
      if (handleSessionError(error)) return;
      if (isAnalysisMissingError(error)) {
        dispatch({ type: "delete_missing", analysisId: item.analysis_id });
        await loadFirstPage();
      } else {
        dispatch({
          type: "delete_failed",
          analysisId: item.analysis_id,
          message: historyErrorMessage(error, "delete"),
        });
      }
    } finally {
      deleting.current.delete(item.analysis_id);
    }
  }

  const columns: DataTableColumn<AnalysisHistoryItem>[] = [
    {
      key: "file",
      header: "Source file",
      render: (item) => <span className="history-table-file"><span className="history-file-mark" aria-hidden="true"><FileCode2 size={16} /></span><span><strong title={item.filename}>{item.filename}</strong><small>Completed {historyDateLabel(item.completed_at)}</small></span></span>,
    },
    {
      key: "findings",
      header: "Findings",
      render: (item) => <span className="history-table-count">{item.finding_count}</span>,
    },
    {
      key: "suggestions",
      header: "Suggestions",
      render: (item) => <span className="history-table-count">{item.suggestion_count}</span>,
    },
    {
      key: "ruff",
      header: "Engine",
      render: (item) => <span className="history-table-status">{item.filename.endsWith(".py")?"Ruff · "+ruffStatusLabel(item.ruff_status):"Tree-sitter"}{item.findings_truncated && <small>Truncated</small>}</span>,
    },
    {
      key: "assistance",
      header: "AI assistance",
      render: (item) => statusLabel(item.ai_status),
    },
    {
      key: "actions",
      header: "Actions",
      className: "history-table-actions-cell",
      render: (item) => <span className="history-table-actions">
        <Link className="history-detail-link" to={`/app/history/${encodeURIComponent(item.analysis_id)}`}>View details <ArrowRight aria-hidden="true" size={14} /></Link>
        <Button
          aria-label={`Delete analysis ${item.filename}`}
          disabled={state.deletingIds.has(item.analysis_id) || !canDeleteAnalysis(state, item.analysis_id)}
          leadingIcon={<Trash2 aria-hidden="true" size={14} />}
          onClick={() => setDeleteTarget(item)}
          variant="quiet"
        >Delete</Button>
      </span>,
    },
  ];

  return (
    <div className="analysis-history-page" aria-busy={state.status === "loading" || state.isRefreshing}>
      <header className="analysis-page-heading history-page-heading">
        <div>
          <p className="eyebrow">PERSONAL WORKSPACE <span className="heading-separator">/</span> ARCHIVE</p>
          <h1>Analysis history</h1>
          <p>Review completed analyses and remove records you no longer need.</p>
        </div>
        <Link className="button button-orange" to="/app/new-analysis"><FileCode2 size={16} /> New analysis <ArrowRight size={15} /></Link>
      </header>

      {state.actionError && <div className="history-message history-error" role="alert">{state.actionError}</div>}
      {state.notice && <div className="history-message history-notice" role="status">{state.notice}</div>}

      {state.status === "loading" && <div className="history-state" role="status"><span className="loading-orbit" /><p>Loading your analysis history…</p></div>}
      {state.status === "error" && (
        <section className="history-state history-state-error" role="alert">
          <span className="history-state-icon"><Clock3 size={19} /></span>
          <div><h2>History could not be loaded</h2><p>{state.loadError}</p>
            <button className="history-secondary-button" onClick={() => void loadFirstPage()} type="button"><RefreshCw size={15} /> Retry</button>
          </div>
        </section>
      )}
      {state.status === "ready" && state.items.length === 0 && (
        <section className="history-state history-empty">
          <span className="history-state-icon"><FileCode2 size={19} /></span>
          <div><p className="eyebrow">YOUR ARCHIVE</p><h2>No analyses yet</h2><p>Completed analyses will appear here so you can revisit their results.</p><Link className="text-link" to="/app/new-analysis">Analyze a source file <ArrowRight size={15} /></Link></div>
        </section>
      )}
      {state.status === "ready" && state.items.length > 0 && (
        <section className="history-section" aria-labelledby="history-list-heading">
          <div className="history-section-heading"><div><p className="eyebrow">SAVED ANALYSES</p><h2 id="history-list-heading">Your history</h2></div>{state.isRefreshing && <span className="history-refreshing" role="status">Refreshing…</span>}</div>
          <DataTable caption="Saved analyses" columns={columns} rowKey={(item) => item.analysis_id} rows={state.items} />
          {state.moreError && <div className="history-more-error" role="alert"><span>{state.moreError}</span><button className="history-secondary-button" onClick={() => void loadMore()} type="button">Retry</button></div>}
          {state.nextCursor !== null && <button className="history-load-more" disabled={state.moreStatus === "loading"} onClick={() => void loadMore()} type="button">{state.moreStatus === "loading" ? <><span className="button-spinner" /> Loading more…</> : "Load more"}</button>}
        </section>
      )}
      <p className="history-retention-note">History contains analysis findings and metadata. Submitted source code is not stored.</p>
      {state.loadError && state.status === "ready" && <div className="history-message history-error" role="alert">{state.loadError}<button className="history-secondary-button" onClick={() => void loadFirstPage()} type="button">Retry</button></div>}
      <Dialog
        description={deleteTarget ? historyDeleteConfirmation(deleteTarget.filename) : undefined}
        onClose={() => setDeleteTarget(null)}
        open={deleteTarget !== null}
        title="Delete this analysis?"
      >
        <div className="ui-dialog-actions">
          <Button onClick={() => setDeleteTarget(null)}>Cancel</Button>
          <Button
            disabled={deleteTarget ? state.deletingIds.has(deleteTarget.analysis_id) : false}
            leadingIcon={<Trash2 aria-hidden="true" size={14} />}
            onClick={() => {
              if (!deleteTarget) return;
              void removeAnalysis(deleteTarget);
              setDeleteTarget(null);
            }}
            variant="danger"
          >Delete analysis</Button>
        </div>
      </Dialog>
    </div>
  );
}
