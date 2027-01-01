import { Guide } from "../components/Guide";
import {defaultFile,languages,language} from "../lib/repairs";
import { useEffect, useState } from "react";
import { ArrowRight, ArrowUpRight, Braces, FileCode2, LockKeyhole, ShieldCheck } from "lucide-react";
import { Link, useNavigate } from "react-router";
import { ApiRequestError, listAnalyses, type AnalysisHistoryItem } from "../lib/api";
import { historyDateLabel } from "../lib/analysisHistory";
import { ThemeControl } from "../components/ThemeControl";

type RecentState =
  | { status: "loading" }
  | { status: "error" }
  | { status: "ready"; items: AnalysisHistoryItem[] };

export function DashboardPage() {
  const [recent, setRecent] = useState<RecentState>({ status: "loading" });
  const [retry, setRetry] = useState(0);
  const navigate = useNavigate();

  useEffect(() => {
    let active = true;
    setRecent({ status: "loading" });
    void listAnalyses(5).then((response) => {
      if (active) setRecent({ status: "ready", items: response.items });
    }).catch((error: unknown) => {
      if (!active) return;
      if (error instanceof ApiRequestError && error.status === 401) {
        navigate("/login", { replace: true, state: { reason: "session" } });
        return;
      }
      setRecent({ status: "error" });
    });
    return () => { active = false; };
  }, [navigate, retry]);

  return (
    <div className="dashboard-page">
      <header className="dashboard-heading">
        <div>
          <p className="eyebrow">PERSONAL WORKSPACE <span className="heading-separator">/</span> OVERVIEW</p>
          <h1>Check your code</h1>
          <p>Find problems, test your examples and compare fixes.</p>
        </div>
        <Link className="button button-orange dashboard-action" to="/app/new-analysis">
          <FileCode2 aria-hidden="true" size={16} /> New analysis <ArrowUpRight aria-hidden="true" size={15} />
        </Link>
      </header>
      <Guide/>

      {recent.status==="ready" && <div className="studio-stats">
        <article><span>Recent checks · last 5</span><strong>{recent.items.length}</strong></article>
        <article><span>Issues reported</span><strong>{recent.items.reduce((sum,item)=>sum+item.finding_count,0)}</strong></article>
        <article><span>Languages</span><strong>{new Set(recent.items.map(item=>language(item.filename)).filter(Boolean)).size}</strong></article>
      </div>}
      <div className="quick-start"><div><strong>Try a Python example</strong><p>Check a discount calculator. Review five cases before choosing whether to run them.</p></div><Link to="/app/new-analysis?sample=repair">Open Python example →</Link></div>
      <section aria-labelledby="recent-analyses-title" className="dashboard-recent">
        <div className="dashboard-section-heading">
          <div><p className="eyebrow">HISTORY</p><h2 id="recent-analyses-title">Recent analyses</h2></div>
          <Link className="dashboard-view-all" to="/app/history">View history <ArrowRight aria-hidden="true" size={15} /></Link>
        </div>

        {recent.status === "loading" && (
          <div className="dashboard-state" aria-busy="true" role="status"><span className="loading-orbit" /><span>Loading recent analyses…</span></div>
        )}
        {recent.status === "error" && (
          <div className="dashboard-state dashboard-state-error" role="alert">
            <p>Recent analyses could not be loaded.</p>
            <button className="history-secondary-button" onClick={() => setRetry((value) => value + 1)} type="button">Retry</button>
          </div>
        )}
        {recent.status === "ready" && recent.items.length === 0 && (
          <div className="dashboard-state dashboard-empty-state">
            <span className="dashboard-empty-icon"><Braces aria-hidden="true" size={20} /></span>
            <div><h3>No analyses yet</h3><p>Start with a source file. Your completed reports will appear here.</p></div>
            <Link className="text-link" to="/app/new-analysis">Analyze a file <ArrowRight aria-hidden="true" size={15} /></Link>
          </div>
        )}
        {recent.status === "ready" && recent.items.length > 0 && (
          <div className="dashboard-recent-list">
            {recent.items.map((item) => (
              <Link className="dashboard-recent-row" key={item.analysis_id} to={`/app/history/${encodeURIComponent(item.analysis_id)}`}>
                <span className="dashboard-file-icon"><FileCode2 aria-hidden="true" size={17} /></span>
                <span className="dashboard-recent-name"><strong>{item.filename}</strong><small>{historyDateLabel(item.completed_at)}</small></span>
                <span className="dashboard-finding-count">{item.finding_count} {item.finding_count === 1 ? "issue" : "issues"}</span>
                <ArrowRight aria-hidden="true" className="dashboard-row-arrow" size={15} />
              </Link>
            ))}
          </div>
        )}
      </section>

      <aside className="dashboard-privacy-note">
        <ShieldCheck aria-hidden="true" size={17} />
        <p><strong>Static analysis, private by design.</strong> Files are inspected without running code. Raw source is not retained with completed results.</p>
        <LockKeyhole aria-hidden="true" className="dashboard-privacy-lock" size={16} />
      </aside>
    </div>
  );
}

export function AppPlaceholderPage({ title, milestone }: { title: string; milestone: string }) {
  return <div className="placeholder-page"><span className="placeholder-icon"><FileCode2 /></span><p className="eyebrow">{milestone} · COMING NEXT</p><h1>{title}</h1><p>This workspace is part of the upcoming analysis experience. The current milestone is focused on the frontend foundation and authentication.</p><Link className="button button-plum" to="/app">Back to overview <ArrowRight size={16} /></Link></div>;
}

export function SettingsPage() {
  return <div className="settings-page">
    <header className="settings-heading"><p className="eyebrow">PREFERENCES</p><h1>Settings</h1><p>Manage the appearance of your ProofTest workspace.</p></header>
    <section aria-labelledby="appearance-section-title" className="settings-section">
      <div><h2 id="appearance-section-title">Appearance</h2><p>Your selection is saved on this device. System follows your operating system preference.</p></div>
      <ThemeControl />
    </section>
    <section className="settings-section">
      <div><h2>New analysis</h2><p>Default language for new files on this device. Uploads use their own extension.</p></div>
      <label>Language <select className="pt-select" defaultValue={defaultFile().split(".").pop()} onChange={e=>localStorage.setItem("pt.defaultExtension",e.target.value)}>{Object.entries(languages).slice(0,7).map(([ext,name])=><option key={ext} value={ext}>{name}</option>)}</select></label>
    </section>
    <Link className="settings-back-link" to="/app/account">My account</Link>
    <section aria-labelledby="account-section-title" className="settings-section settings-account-section">
      <div><h2 id="account-section-title">Account and security</h2><p>Sign in with Google. Your reports are private to your account.</p></div>
      <div className="settings-info"><span><ShieldCheck aria-hidden="true" size={16} /> Server-managed session</span><span><Braces aria-hidden="true" size={16} /> Static analysis by default</span></div>
    </section>
    <Link className="settings-back-link" to="/app"><ArrowRight aria-hidden="true" size={15} /> Back to overview</Link>
  </div>;
}
