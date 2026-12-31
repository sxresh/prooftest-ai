import { ArrowLeft, CircleHelp, Clock3, FileCode2, LayoutDashboard, LogOut, Menu, Settings2, ShieldCheck, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router";
import { loadSession, logout, type SessionState } from "../lib/api";
import { useAnalysisResult } from "../lib/analysisResultContext";
import { Brand } from "./Brand";
import { ThemeToggle } from "./ThemeToggle";

const navItems = [
  { label: "Overview", to: "/app", icon: LayoutDashboard, end: true },
  { label: "New analysis", to: "/app/new-analysis", icon: FileCode2 },
  { label: "History", to: "/app/history", icon: Clock3 },
];

export function WorkspaceNavigation({ onNavigate }: { onNavigate: () => void }) {
  return (
    <nav aria-label="Application navigation" className="app-nav">
      {navItems.map(({ label, to, icon: Icon, end }) => (
        <NavLink key={label} className={({ isActive }) => `app-nav-link${isActive ? " active" : ""}`} end={end} onClick={onNavigate} to={to}>
          <Icon size={17} strokeWidth={1.8} /><span>{label}</span>
        </NavLink>
      ))}
    </nav>
  );
}

export function AppShell() {
  const [session, setSession] = useState<SessionState>({ status: "checking" });
  const [menuOpen, setMenuOpen] = useState(false);
  const [signingOut, setSigningOut] = useState(false);
  const sidebarRef = useRef<HTMLElement>(null);
  const menuButtonRef = useRef<HTMLButtonElement>(null);
  const { setAnalysisResponse, setProject } = useAnalysisResult();
  const navigate = useNavigate();
  const location = useLocation();
  useEffect(()=>{if(!["/app/results","/app/new-analysis"].includes(location.pathname)) {setProject([]);setAnalysisResponse(null)}},[location.pathname,setAnalysisResponse,setProject]);
  useEffect(() => () => {setProject([]);setAnalysisResponse(null)}, [setAnalysisResponse,setProject]);
  const currentPage = location.pathname.split("/").filter(Boolean).at(-1) ?? "app";
  const pageTitle = location.pathname.startsWith("/app/history/")
    ? "Analysis detail"
    : currentPage === "app"
      ? "Overview"
      : currentPage.split("-").map((part) => part[0]?.toUpperCase() + part.slice(1)).join(" ");

  useEffect(() => {
    let active = true;
    void loadSession().then((next) => { if (active) setSession(next); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (session.status === "unauthenticated") {
      setProject([]);
    setAnalysisResponse(null);
      navigate("/login", { replace: true, state: { reason: "session" } });
    }
  }, [navigate, session, setAnalysisResponse,setProject]);

  useEffect(() => {
    if (!menuOpen) return;
    const sidebar = sidebarRef.current;
    const focusable = sidebar?.querySelectorAll<HTMLElement>("a[href], button:not(:disabled)") ?? [];
    focusable[0]?.focus();

    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setMenuOpen(false);
        menuButtonRef.current?.focus();
        return;
      }
      if (event.key !== "Tab" || focusable.length === 0) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [menuOpen]);

  useEffect(()=>setMenuOpen(false),[location.pathname]);

  async function handleLogout() {
    if (session.status !== "authenticated") return;
    setProject([]);
    setAnalysisResponse(null);
    setSigningOut(true);
    try {
      await logout(session.csrfToken);
      navigate("/login?logged_out=1", { replace: true });
    } catch (error) {
      setSession({ status: "error", message: error instanceof Error ? error.message : "Sign out failed. Please retry." });
    } finally {
      setSigningOut(false);
    }
  }

  if (session.status === "checking" || session.status === "unauthenticated") {
    return <main className="center-state"><span className="loading-orbit" /><p>Checking your session…</p></main>;
  }
  if (session.status === "error") {
    return <main className="center-state"><div className="state-card"><span className="state-icon"><ShieldCheck /></span><p className="eyebrow">SESSION CHECK</p><h1>We couldn’t verify your session.</h1><p>{session.message}</p><Link className="button button-orange" to="/login">Return to sign in <ArrowLeft size={16} /></Link></div></main>;
  }

  return (
    <div className="app-frame">
      <aside aria-label="Workspace sidebar" className={`app-sidebar${menuOpen ? " sidebar-open" : ""}`} id="app-sidebar" ref={sidebarRef}>
        <div className="sidebar-top"><Brand compact /><button aria-label="Close navigation" className="sidebar-close" onClick={() => { setMenuOpen(false); menuButtonRef.current?.focus(); }}><X size={19} /></button></div>
        <details className="workspace-menu" onKeyDown={e=>{if(e.key==="Escape"){e.currentTarget.open=false;e.currentTarget.querySelector("summary")?.focus()}}} onBlur={e=>{if(!e.currentTarget.contains(e.relatedTarget))e.currentTarget.open=false}}>
          <summary className="workspace-switch"><span className="workspace-avatar" aria-hidden="true">P</span><strong>Personal workspace</strong><span aria-hidden="true">⌄</span></summary>
          <div onClick={e=>{e.currentTarget.closest("details")!.open=false;setMenuOpen(false)}}>
            <Link to="/app">Overview</Link><Link to="/app/account">My account</Link><Link to="/app/settings">Settings</Link>
            <button disabled={signingOut} onClick={()=>void handleLogout()}>Sign out</button>
          </div>
        </details>
        <Link className="sidebar-label" onClick={()=>setMenuOpen(false)} to="/app">WORKSPACE</Link>
        <WorkspaceNavigation onNavigate={() => setMenuOpen(false)} />
        <div className="sidebar-spacer" />
        <div className="sidebar-bottom"><Link className="app-nav-link" onClick={()=>setMenuOpen(false)} to="/app/settings"><Settings2 size={17} /><span>Settings</span></Link><a className="app-nav-link" href="mailto:support@prooftest.ai"><CircleHelp size={17} /><span>Help & support</span><ArrowLeft className="help-arrow" size={14} /></a>
          <div className="sidebar-account"><span className="account-avatar" aria-hidden="true">PT</span><Link to="/app/account" onClick={()=>setMenuOpen(false)}><strong>My account</strong><small>Signed in</small></Link><button aria-label={signingOut ? "Signing out" : "Sign out"} className="icon-button" disabled={signingOut} onClick={() => void handleLogout()}><LogOut size={17} /></button></div>
        </div>
      </aside>
      {menuOpen && <button className="sidebar-backdrop" aria-label="Close navigation" onClick={() => setMenuOpen(false)} />}
      <div className="app-main">
        <header className="app-topbar"><button aria-controls="app-sidebar" aria-expanded={menuOpen} aria-label={menuOpen ? "Close navigation" : "Open navigation"} className="sidebar-open-button" onClick={() => setMenuOpen(true)} ref={menuButtonRef}><Menu size={20} /></button><div className="breadcrumbs"><Link to="/app" onClick={()=>setMenuOpen(false)}>Workspace</Link><span className="crumb-slash">/</span><strong>{pageTitle}</strong></div><div className="topbar-right"><ThemeToggle /><button aria-label={signingOut ? "Signing out" : "Sign out"} className="topbar-logout" disabled={signingOut} onClick={() => void handleLogout()}><LogOut size={16} /><span>Sign out</span></button></div></header>
        <main className="app-content"><Outlet context={{ session }} /></main>
        <footer className="app-footer"><span>ProofTest AI</span><span>Static analysis by default · Raw source is not retained with completed results.</span></footer>
      </div>
    </div>
  );
}
