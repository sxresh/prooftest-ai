import net from "node:net";
import { expect, isValidProvisionMessage, sessionCookieOptions, test } from "./fixtures.mjs";

const frontendOrigin = "http://localhost:5175";
const backendOrigin = "http://localhost:8000";
const sourceSentinel = "e2e-source-comment-sentinel-7c2a";
const literalSentinel = "e2e-string-literal-sentinel-7c2a";
const source = [
  "def e2e_sample_function(e2e_sample_parameter):",
  `    e2e_unused_variable = \"${literalSentinel}\"  # ${sourceSentinel}`,
  "    return len(e2e_sample_parameter)",
].join("\n");

let sessionBundle;
let sessionBundlePromise;
let runId;
const analysisIds = [];
let pageErrors = [];

function channelRequest(message) {
  const pipeName = process.env.PROOFTEST_E2E_PIPE_NAME;
  const runId = process.env.PROOFTEST_E2E_RUN_ID;
  if (typeof pipeName !== "string" || !pipeName.startsWith("\\\\.\\pipe\\") ||
      typeof runId !== "string" || !/^[0-9a-f-]{36}$/i.test(runId)) {
    throw new Error("The trusted E2E session channel is unavailable.");
  }

  return new Promise((resolve, reject) => {
    const socket = net.createConnection(pipeName);
    const chunks = [];
    let response;
    let acknowledgementSent = false;
    let settled = false;
    socket.setTimeout(10_000);
    socket.once("connect", () => socket.write(`${JSON.stringify({ ...message, run_id: runId })}\n`));
    socket.on("data", (chunk) => {
      if (response !== undefined) return;
      chunks.push(Buffer.from(chunk));
      const bytes = Buffer.concat(chunks);
      if (bytes.length > 65_536) {
        socket.destroy(new Error("E2E IPC response exceeded its size limit."));
        return;
      }
      const newline = bytes.indexOf(10);
      if (newline < 0) return;
      try {
        response = JSON.parse(bytes.subarray(0, newline).toString("utf8"));
        socket.write('{"ack":true}\n', (error) => {
          if (error) {
            if (!settled) {
              settled = true;
              reject(new Error("The trusted E2E session channel failed."));
            }
            return;
          }
          acknowledgementSent = true;
        });
      } catch {
        settled = true;
        reject(new Error("The trusted E2E session channel returned an invalid response."));
        socket.destroy();
      }
    });
    socket.once("timeout", () => socket.destroy(new Error("E2E IPC timed out.")));
    socket.once("error", () => {
      if (settled) return;
      settled = true;
      if (response !== undefined && acknowledgementSent) resolve(response);
      else reject(new Error("The trusted E2E session channel failed."));
    });
    socket.once("end", () => {
      if (settled) return;
      settled = true;
      if (response !== undefined && acknowledgementSent) resolve(response);
      else reject(new Error("The trusted E2E session channel closed before responding."));
    });
  });
}

function provisionedSession() {
  sessionBundlePromise ??= channelRequest({ action: "provision" }).then((message) => {
    if (!isValidProvisionMessage(message)) {
      throw new Error("The trusted E2E session provisioner failed.");
    }
    runId = message.run_id;
    sessionBundle = message.sessions;
    return sessionBundle;
  });
  return sessionBundlePromise;
}

async function setSessionCookie(context, session) {
  await context.addCookies([sessionCookieOptions(session, frontendOrigin)]);
}

test.describe.configure({ mode: "serial" });

test.beforeEach(({ page }) => {
  pageErrors = [];
  page.on("pageerror", (error) => pageErrors.push(error.name));
});

test.afterEach(() => {
  expect(pageErrors).toEqual([]);
});

test.afterAll(async () => {
  if (sessionBundle) {
    const result = await channelRequest({ action: "analysis_ids", run_id: runId, ids: analysisIds });
    expect(result.ok).toBe(true);
  }
});

test("unauthenticated protected routes return to login", async ({ page }) => {
  const csrfResponses = [];
  page.on("response", (response) => {
    if (new URL(response.url()).pathname === "/auth/csrf") csrfResponses.push(response.status());
  });

  await page.goto("/app");
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByRole("heading", { name: "Sign in to ProofTest AI" })).toBeVisible();
  await expect(page.getByText("Personal workspace")).toHaveCount(0);
  expect(csrfResponses).toContain(401);
});

test("authenticated dashboard, workspace, and empty history load", async ({ page, context }) => {
  const bundle = await provisionedSession();
  await setSessionCookie(context, bundle.owner);

  const csrfResponse = page.waitForResponse(
    (response) => new URL(response.url()).pathname === "/auth/csrf" && response.status() === 200,
  );
  await page.goto("/app");
  await csrfResponse;
  await expect(page.getByRole("heading", { name: "Check your code" })).toBeVisible();
  await expect(page.getByRole("link", { name: /new analysis/i }).first()).toBeVisible();

  await page.getByRole("link", { name: /view history/i }).click();
  await expect(page.getByRole("heading", { name: "Analysis history" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "No analyses yet" })).toBeVisible();

  await page
    .locator("header.history-page-heading")
    .getByRole("link", { name: "New analysis", exact: true })
    .click();
  await expect(page.getByRole("heading", { name: "New analysis" })).toBeVisible();
  await expect(page.getByLabel("Python filename")).toBeVisible();
  await page.getByRole("button", {name:"Use plain text"}).click();
  await expect(page.getByRole("textbox", { name: "Python source code" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Download report" })).toHaveCount(0);
});

test("analysis, history detail, and all persisted report downloads work", async ({ page, context }) => {
  const bundle = await provisionedSession();
  await setSessionCookie(context, bundle.owner);
  await page.goto("/app/new-analysis");
  await expect(page.getByRole("heading", { name: "New analysis" })).toBeVisible();

  const filename = `playwright-${bundle.run_id}.py`;
  await page.getByLabel("Python filename").fill(filename);
  await page.getByRole("textbox", { name: "Python source code" }).fill(source);

  const analysisResponsePromise = page.waitForResponse((response) => {
    const request = response.request();
    return request.method() === "POST" && new URL(response.url()).pathname === "/api/v1/analyses";
  });
  await page.getByRole("button", { name: "Analyze Python" }).click();
  const analysisResponse = await analysisResponsePromise;
  expect(analysisResponse.status()).toBe(201);
  const analysis = await analysisResponse.json();
  analysisIds.push(analysis.analysis_id);
  expect(analysis.filename).toBe(filename);
  expect(analysis.status).toBe("completed");
  expect(analysis.findings.length).toBeGreaterThan(0);
  expect(analysis.suggestions).toEqual([]);
  expect(analysis.ai_assistance.status).toBe("not_requested");
  expect(analysis.source_text).toBeUndefined();
  expect(JSON.stringify(analysis)).not.toContain(source);
  expect(JSON.stringify(analysis)).not.toContain(sourceSentinel);
  expect(JSON.stringify(analysis)).not.toContain(literalSentinel);
  await expect(page.getByRole("heading", { name: filename })).toBeVisible();
  await page.getByRole("button", { name: "View results" }).click();
  await expect(page.getByRole("heading", { name: filename })).toBeVisible();
  await page.getByRole("button",{name:/^Problems \(/}).click();
  await expect(page.getByRole("region",{name:/Problems/})).toBeVisible();
  await page.getByRole("button",{name:"Report",exact:true}).click();
  await expect(page.getByRole("region", { name: "Analysis summary" })).toBeVisible();


  const reports = [
    { label: "JSON", format: "json", extension: ".json", mediaType: "application/json" },
    { label: "SARIF", format: "sarif", extension: ".sarif", mediaType: "json" },
    { label: "HTML", format: "html", extension: ".html", mediaType: "text/html" },
    { label: "PDF", format: "pdf", extension: ".pdf", mediaType: "application/pdf" },
  ];
  for (const report of reports) {
    const responsePromise = page.waitForResponse((response) =>
      new URL(response.url()).pathname.endsWith(`/reports/${report.format}`),
    );
    const downloadPromise = page.waitForEvent("download");
    await page.getByRole("button", { name: `Download ${report.label} report` }).click();
    const [response, download] = await Promise.all([responsePromise, downloadPromise]);
    expect(response.status()).toBe(200);
    expect(response.headers()["content-type"]).toContain(report.mediaType);
    expect(download.suggestedFilename()).toMatch(new RegExp(`${report.extension.replace(".", "\\.")}$`));
    const body = await response.body();
    expect(body.length).toBeGreaterThan(0);
    const downloadStream = await download.createReadStream();
    expect(downloadStream).not.toBeNull();
    const downloadChunks = [];
    for await (const chunk of downloadStream) downloadChunks.push(Buffer.from(chunk));
    const downloadedBody = Buffer.concat(downloadChunks);
    expect(downloadedBody.length).toBeGreaterThan(0);
    expect(downloadedBody.equals(body)).toBe(true);
    const bodyText = body.toString("utf8");
    expect(bodyText).not.toContain(source);
    expect(bodyText).not.toContain(sourceSentinel);
    expect(bodyText).not.toContain(literalSentinel);
    if (report.format === "json" || report.format === "sarif") JSON.parse(bodyText);
    if (report.format === "html") expect(bodyText.toLowerCase()).toContain("<!doctype html");
    if (report.format === "pdf") expect(body.subarray(0, 5).toString("ascii")).toBe("%PDF-");
  }

  await page.getByRole("navigation", { name: "Application navigation" }).getByRole("link", { name: "History", exact: true }).click();
  await expect(page.getByRole("row").filter({ hasText: filename })).toBeVisible();
  await page.getByRole("row").filter({ hasText: filename }).getByRole("link", { name: "View details", exact: true }).click();
  await expect(page.getByRole("heading", { name: filename })).toBeVisible(); await checkUpload(page);
});

test("CSRF and ownership boundaries reject unsafe or foreign requests", async ({ page, context }) => {
  const bundle = await provisionedSession();
  const analysisId = analysisIds.at(-1);
  expect(analysisId).toBeTruthy();
  await setSessionCookie(context, bundle.owner);
  await page.goto("/app");

  const payload = JSON.stringify({
    source: { kind: "text", filename: "csrf-check.py", source_text: "def safe():\n    return 1\n" },
    include_ai_explanation: false,
  });
  const withoutCsrf = await page.evaluate(async (body) => {
    const response = await fetch("/api/v1/analyses", {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body,
    });
    return response.status;
  }, payload);
  expect(withoutCsrf).toBe(403);

  const invalidCsrf = await page.evaluate(async (body) => {
    const response = await fetch("/api/v1/analyses", {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": "invalid-test-token" },
      body,
    });
    return response.status;
  }, payload);
  expect(invalidCsrf).toBe(403);

  const wrongOrigin = await context.request.get(`${backendOrigin}/auth/csrf`, {
    headers: { Origin: "http://localhost:5174" },
  });
  expect(wrongOrigin.status()).toBe(403);

  await context.clearCookies();
  await setSessionCookie(context, bundle.foreign);
  const foreignReport = await page.evaluate(async (id) => {
    const response = await fetch(`/api/v1/analyses/${encodeURIComponent(id)}/reports/json`, {
      credentials: "include",
    });
    return response.status;
  }, analysisId);
  expect(foreignReport).toBe(404);
});

test("expired sessions are rejected without changing session policy", async ({ page, context }) => {
  const bundle = await provisionedSession();
  await setSessionCookie(context, bundle.expired);
  const csrfStatuses = [];
  page.on("response", (response) => {
    if (new URL(response.url()).pathname === "/auth/csrf") csrfStatuses.push(response.status());
  });

  await page.goto("/app");
  await expect(page).toHaveURL(/\/login$/);
  expect(csrfStatuses).toContain(401);
});

test("logout revokes the session and the old session cannot be reused", async ({ page, context }) => {
  const bundle = await provisionedSession();
  await setSessionCookie(context, bundle.owner);
  await page.goto("/app");
  await expect(page.getByRole("heading", { name: "Check your code" })).toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).first().click();
  await expect(page).toHaveURL(/\/login\?logged_out=1$/);
  await expect(page.getByRole("status")).toContainText("signed out securely");

  await setSessionCookie(context, bundle.owner);
  await page.goto("/app");
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByRole("heading", { name: "Sign in to ProofTest AI" })).toBeVisible();
});

async function checkUpload(page) {
  await page.goto("/app/new-analysis");
  async function submit(name) {
    const response = page.waitForResponse(r=>r.request().method()==="POST" && new URL(r.url()).pathname==="/api/v1/analyses");
    await page.getByRole("button",{name}).click();
    const result = await response;
    expect(result.status()).toBe(201);
    analysisIds.push((await result.json()).analysis_id);
  }
  const input = "const same = a == b;";
  await page.getByLabel("Upload code").setInputFiles({
    name:"review.js",mimeType:"text/javascript",buffer:Buffer.from(input),
  });
  await submit("Analyze JavaScript");
  await page.getByRole("button",{name:"View results"}).click();
  await page.getByRole("button",{name:/^Problems \(/}).click();
  await page.locator(".pt-explain summary").click();
  await expect(page.locator(".pt-explain p")).toContainText("Loose equality");
  await expect(page.locator(".pt-explain pre")).toContainText("===");
  await page.getByRole("button",{name:"Code",exact:true}).click();
  await page.getByText("Preview suggested edits").click();
  await page.getByText("Show editor").click();
  await expect(page.getByLabel("Code draft")).toHaveValue("const same = a === b;");
  await submit("Check code again");
  await expect(page.getByText(/0 remaining issues/)).toBeVisible();
  for (const label of ["Download review.fixed.js","Download code PDF"]) {
    const pending = page.waitForEvent("download");
    await page.getByRole("button",{name:label}).click();
    const download = await pending;
    const chunks = [];
    for await (const chunk of await download.createReadStream()) chunks.push(chunk);
    const body = Buffer.concat(chunks);
    if (label.endsWith("PDF")) expect(body.subarray(0,5).toString()).toBe("%PDF-");
    else expect(body.toString()).toBe("const same = a === b;");
  }

  await page.getByRole("button",{name:"Report",exact:true}).click();
  const saved = page.waitForEvent("download");
  await page.getByRole("button",{name:"Download JSON report"}).click();
  expect((await saved).suggestedFilename()).toMatch(/\.json$/);
  await page.goto("/app/new-analysis");
  const upload = page.getByLabel("Upload code");
  const limit = 2 * 1024 * 1024;
  await upload.setInputFiles({name:"large.js",mimeType:"text/javascript",buffer:Buffer.alloc(limit+1,65)});
  await expect(page.getByText("File exceeds 2 MiB.")).toBeVisible();
  const large = Buffer.from("//"+"a".repeat(limit-2));
  await upload.setInputFiles({name:"large.js",mimeType:"text/javascript",buffer:large});
  await submit("Analyze JavaScript");
  await expect(page.getByRole("heading",{name:"large.js"})).toBeVisible();
  await page.goto("/login");
  for (const width of [375,1280]) {
    await page.setViewportSize({width,height:800});
    await expect(page.getByRole("link",{name:/Continue with Google/})).toBeVisible();
    await expect(page.getByText("What Google shares")).toBeVisible();
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  }
  await page.goto("/how-it-works");
  await page.getByRole("button",{name:/Next step/}).click();
  await expect(page.locator(".pt-sample")).toContainText("JS-EQUALITY");
  await page.getByRole("link",{name:"Workspace",exact:true}).click();
  await page.getByRole("link",{name:"Settings",exact:true}).click();
  await page.getByLabel("Language").selectOption("java");
  await page.getByRole("link",{name:"My account",exact:true}).click();
  await expect(page.getByRole("heading",{name:"My account"})).toBeVisible();
  await expect(page.getByText(/Latest report/)).toBeVisible();
  const fullName = page.getByLabel("Full name");
  const contact = page.getByLabel("Contact email");
  await fullName.fill("Sample User");
  await contact.fill("sample@example.test");
  await page.getByRole("button",{name:"Save details"}).click();
  await expect(page.getByText("Details saved on this device.")).toBeVisible();
  await page.reload();
  await expect(fullName).toHaveValue("Sample User");
  await expect(contact).toHaveValue("sample@example.test");
  await page.getByRole("button",{name:"Clear details"}).click();
  await page.reload();
  await expect(fullName).toBeEnabled();
  await expect(fullName).toHaveValue("");
  await expect(contact).toHaveValue("");
  await page.getByRole("navigation",{name:"Application navigation"}).getByRole("link",{name:"New analysis"}).click();
  await expect(page.getByLabel("Java filename")).toHaveValue("Main.java");
}
