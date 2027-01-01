import {useEffect} from "react";
import {useLocation} from "react-router";
import {AccountPage} from "./pages/AccountPage";
import { Navigate, Route, Routes } from "react-router";
import { AppShell } from "./components/AppShell";
import { DashboardPage, SettingsPage } from "./pages/DashboardPage";
import { HowItWorksPage } from "./pages/HowItWorksPage";
import { LandingPage } from "./pages/LandingPage";
import { LoginPage } from "./pages/LoginPage";
import { AnalysisWorkspacePage } from "./pages/AnalysisWorkspacePage";
import { AnalysisResultProvider } from "./lib/analysisResultContext";
import { AnalysisResultsPage } from "./pages/AnalysisResultsPage";
import { AnalysisHistoryPage } from "./pages/AnalysisHistoryPage";
import { AnalysisDetailPage } from "./pages/AnalysisDetailPage";

function NotFoundPage() {
  return <main className="center-state"><div className="state-card"><p className="eyebrow">404 · NOT FOUND</p><h1>This page isn’t in the workspace.</h1><p>The address may have changed, or the page may not be available yet.</p><a className="button button-orange" href="/">Back to home</a></div></main>;
}

export default function App() {
  const {pathname}=useLocation();
  useEffect(()=>{
    const titles:Record<string,string>={"/":"Code checks and testing","/login":"Sign in","/app":"Workspace","/app/new-analysis":"Check code","/app/results":"Results","/app/history":"History","/how-it-works":"How it works"};
    document.title=(titles[pathname] ?? "Code review")+" | ProofTest";
  },[pathname]);
  return <AnalysisResultProvider><Routes>
      <Route path="/" element={<LandingPage />} />
      <Route path="/how-it-works" element={<HowItWorksPage />} />
      <Route path="/login" element={<LoginPage />} />
      <Route path="/app" element={<AppShell />}>
        <Route index element={<DashboardPage />} />
        <Route path="new-analysis" element={<AnalysisWorkspacePage />} />
        <Route path="results" element={<AnalysisResultsPage />} />
        <Route path="history" element={<AnalysisHistoryPage />} />
        <Route path="history/:analysisId" element={<AnalysisDetailPage />} />
        <Route path="findings" element={<Navigate replace to="/app/history" />} />
        <Route path="account" element={<AccountPage />} />
        <Route path="settings" element={<SettingsPage />} />
      </Route>
      <Route path="*" element={<NotFoundPage />} />
      <Route path="/app/*" element={<Navigate replace to="/app" />} />
    </Routes></AnalysisResultProvider>;
}
