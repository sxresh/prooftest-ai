import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { after, before, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { FileText } from "lucide-react";
import { MemoryRouter, Outlet, Route, Routes } from "react-router";
import { createServer } from "vite";
import { readThemePreference, resolveTheme, saveThemePreference } from "../src/lib/theme.ts";

let vite;
let screens;

before(async () => {
  vite = await createServer({
    appType: "custom",
    configFile: path.resolve("vite.config.ts"),
    logLevel: "silent",
    server: { middlewareMode: true },
  });

  const [landing, howItWorks, login, appShell, dashboard, workspace, history, results, detail, resultContext, themeProvider] = await Promise.all([
    vite.ssrLoadModule("/src/pages/LandingPage.tsx"),
    vite.ssrLoadModule("/src/pages/HowItWorksPage.tsx"),
    vite.ssrLoadModule("/src/pages/LoginPage.tsx"),
    vite.ssrLoadModule("/src/components/AppShell.tsx"),
    vite.ssrLoadModule("/src/pages/DashboardPage.tsx"),
    vite.ssrLoadModule("/src/pages/AnalysisWorkspacePage.tsx"),
    vite.ssrLoadModule("/src/pages/AnalysisHistoryPage.tsx"),
    vite.ssrLoadModule("/src/pages/AnalysisResultsPage.tsx"),
    vite.ssrLoadModule("/src/pages/AnalysisDetailPage.tsx"),
    vite.ssrLoadModule("/src/lib/analysisResultContext.tsx"),
    vite.ssrLoadModule("/src/lib/ThemeProvider.tsx"),
  ]);

  screens = {
    LandingPage: landing.LandingPage,
    HowItWorksPage: howItWorks.HowItWorksPage,
    LoginPage: login.LoginPage,
    WorkspaceNavigation: appShell.WorkspaceNavigation,
    DashboardPage: dashboard.DashboardPage,
    SettingsPage: dashboard.SettingsPage,
    AnalysisWorkspacePage: workspace.AnalysisWorkspacePage,
    AnalysisHistoryPage: history.AnalysisHistoryPage,
    AnalysisResultsPage: results.AnalysisResultsPage,
    ReportDownloadButton: results.ReportDownloadButton,
    AnalysisDetailPage: detail.AnalysisDetailPage,
    AnalysisResultProvider: resultContext.AnalysisResultProvider,
    ThemeProvider: themeProvider.ThemeProvider,
  };
});

after(async () => {
  await vite?.close();
});

function render(component, { route = "/", authenticatedApp = false, props = {} } = {}) {
  const page = createElement(component, props);
  const routes = authenticatedApp
    ? createElement(Routes, null,
      createElement(Route, {
        path: "/app",
        element: createElement(Outlet, { context: { session: { status: "authenticated", csrfToken: "test-token" } } }),
      },
      createElement(Route, { index: true, element: page }),
      createElement(Route, { path: "new-analysis", element: page }),
      createElement(Route, { path: "results", element: page }),
      createElement(Route, { path: "history", element: page }),
      createElement(Route, { path: "history/:analysisId", element: page }),
      createElement(Route, { path: "settings", element: page })))
    : page;
  const routedPage = createElement(MemoryRouter, { initialEntries: [route] }, routes);
  const appContent = authenticatedApp
    ? createElement(screens.AnalysisResultProvider, null, routedPage)
    : routedPage;
  const content = createElement(screens.ThemeProvider, null, appContent);
  return renderToStaticMarkup(content);
}

test("landing page describes implemented static analysis without fabricated findings", () => {
  const html = render(screens.LandingPage);
  assert.match(html, /STATIC ANALYSIS · 7 LANGUAGES/);
  assert.match(html, /Python AST and Ruff/);
  for (const section of ["technology","transparency","how-it-works"]) assert.ok(html.includes(`id="${section}"`));
  assert.doesNotMatch(html, /Example finding|parser\.py:12|AST101/);
  assert.doesNotMatch(html, /window-dots|preview-window|SAMPLE PREVIEW/);
});

test("how-it-works page renders its analysis steps", () => {
  const html = render(screens.HowItWorksPage, { route: "/how-it-works" });
  assert.match(html, /Understand the code/);
  assert.match(html, /Python AST parses the source/);
  assert.match(html, /50,000 lines maximum/);
  assert.match(html, /never imported or executed/);
});

test("login page retains the Google sign-in action and security information", () => {
  const html = render(screens.LoginPage, { route: "/login" });
  assert.match(html, /Continue with Google/);
  assert.match(html, /securely with your Google account/);
  assert.match(html, /What Google shares/);
  assert.match(html, /verified email/);
});

test("workspace navigation links only to implemented destinations", () => {
  const html = render(screens.WorkspaceNavigation);
  assert.match(html, /Overview/);
  assert.match(html, /New analysis/);
  assert.match(html, /History/);
  assert.doesNotMatch(html, /Findings/);
  assert.doesNotMatch(html, /nav-badge|>M12</);
});

test("dashboard screen renders its loading state and analysis entry point", () => {
  const html = render(screens.DashboardPage, { route: "/app", authenticatedApp: true });
  assert.match(html, /Recent analyses/);
  assert.match(html, /Loading recent analyses/);
  assert.match(html, /New analysis/);
});

test("settings page exposes system, light, and dark appearance preferences", () => {
  const html = render(screens.SettingsPage, { route: "/app/settings", authenticatedApp: true });
  assert.match(html, /Appearance/);
  assert.match(html, /System/);
  assert.match(html, /Light/);
  assert.match(html, /Dark/);
  assert.match(html, /Server-managed session/);
});

test("analysis workspace renders an empty, labeled editor", () => {
  const html = render(screens.AnalysisWorkspacePage, { route: "/app/new-analysis", authenticatedApp: true });
  assert.match(html, /Python filename/);
  assert.match(html, /Python source code/);
  assert.match(html, /Paste Python source here/);
  assert.match(html, /Analyze Python/);
});

test("history screen renders the accessible loading state", () => {
  const html = render(screens.AnalysisHistoryPage, { route: "/app/history", authenticatedApp: true });
  assert.match(html, /Analysis history/);
  assert.match(html, /Loading your analysis history/);
});

test("results and detail screens render safe empty and loading states", () => {
  const resultHtml = render(screens.AnalysisResultsPage, { route: "/app/results", authenticatedApp: true });
  const detailHtml = render(screens.AnalysisDetailPage, { route: "/app/history/example", authenticatedApp: true });
  assert.match(resultHtml, /Results unavailable/);
  assert.match(detailHtml, /Loading saved analysis/);
});

const savedAnalysisResponse = {
  analysis_id: "an_12345678-1234-5678-1234-567812345678",
  status: "completed",
  created_at: "2026-12-01T10:00:00Z",
  completed_at: "2026-12-01T10:00:01Z",
  filename: "src/example.py",
  ruff_status: "completed",
  ruff_message: null,
  findings_truncated: false,
  findings: [],
  suggestions: [],
  ai_assistance: { status: "not_requested", code: null },
};

test("saved analysis results offer PDF, JSON, SARIF and HTML downloads", () => {
  const html = render(screens.AnalysisResultsPage, {
    route: "/app/results",
    authenticatedApp: true,
    props: { response: savedAnalysisResponse },
  });

  for (const format of ["PDF", "JSON", "SARIF", "HTML"]) {
    assert.match(html, new RegExp(`Download ${format} report`));
  }
  assert.match(html, /Download report/);
});

test("an in-memory result without a persisted identifier shows no report downloads", () => {
  const html = render(screens.AnalysisResultsPage, {
    route: "/app/results",
    authenticatedApp: true,
    props: { response: { ...savedAnalysisResponse, analysis_id: null } },
  });

  assert.doesNotMatch(html, /Download (?:PDF|JSON|SARIF|HTML) report/);
});

test("the active report format exposes an accessible disabled loading state", () => {
  const html = render(screens.ReportDownloadButton, {
    props: {
      format: "pdf",
      label: "PDF",
      icon: FileText,
      isDownloading: true,
      onDownload() {},
    },
  });

  assert.match(html, /disabled=""/);
  assert.match(html, /aria-busy="true"/);
  assert.match(html, /Downloading PDF report/);
  assert.match(html, /Downloading…/);
});

test("theme defaults to system preference and manual choices override it", () => {
  const values = new Map();
  const storage = {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
  };

  assert.equal(readThemePreference(storage), "system");
  assert.equal(resolveTheme(readThemePreference(storage), true), "dark");
  assert.equal(resolveTheme(readThemePreference(storage), false), "light");

  saveThemePreference(storage, "light");
  assert.equal(resolveTheme(readThemePreference(storage), true), "light");
  saveThemePreference(storage, "dark");
  assert.equal(resolveTheme(readThemePreference(storage), false), "dark");
  saveThemePreference(storage, "system");
  assert.equal(resolveTheme(readThemePreference(storage), true), "dark");
});

test("invalid or unavailable stored theme preferences fall back to system", () => {
  assert.equal(readThemePreference({ getItem: () => "sepia", setItem() {} }), "system");
  assert.equal(readThemePreference({ getItem() { throw new Error("storage unavailable"); }, setItem() {} }), "system");
});

test("theme bootstrap runs before the app module and both palettes are defined", async () => {
  const html = await readFile("index.html", "utf8");
  const css = await readFile("src/index.css", "utf8");
  assert.ok(html.indexOf("prooftest-theme-preference") < html.indexOf('/src/main.tsx'));
  assert.match(html, /prefers-color-scheme: dark/u);
  assert.match(html, /document\.documentElement\.dataset\.theme/u);
  for (const color of ["#F6F8FA", "#FFFFFF", "#1F2328", "#656D76", "#D1D9E0", "#1F883D", "#0D1117", "#161B22", "#E6EDF3", "#9198A1", "#30363D", "#238636"]) {
    assert.ok(css.toLowerCase().includes(color.toLowerCase()), `Missing theme token ${color}`);
  }
});
