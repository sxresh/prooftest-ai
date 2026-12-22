import { chromium, expect, test as base } from "@playwright/test";
import { isAbsolute } from "node:path";

export function browserEnvironment(source) {
  const allowed = ["PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "COMSPEC", "PATHEXT"];
  return Object.fromEntries(
    allowed.filter((name) => typeof source[name] === "string").map((name) => [name, source[name]]),
  );
}

export function edgeLaunchOptions(source) {
  const executablePath = source?.PROOFTEST_E2E_EDGE_EXECUTABLE;
  if (typeof executablePath !== "string" || !isAbsolute(executablePath)) {
    throw new Error("A verified Microsoft Edge executable is unavailable.");
  }
  return {
    channel: "msedge",
    executablePath,
    headless: true,
    env: browserEnvironment(source),
  };
}

export function sessionCookieOptions(session, frontendOrigin) {
  const cookieUrl = new URL(frontendOrigin);
  cookieUrl.protocol = "https:";
  return {
    name: "__Host-pt_session",
    value: session.session_token,
    url: cookieUrl.origin,
    secure: true,
    httpOnly: true,
    sameSite: "Lax",
  };
}

export function isValidProvisionMessage(message) {
  const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  const token = /^[A-Za-z0-9_-]{43}$/;
  if (!message?.ok || typeof message.run_id !== "string" || !uuid.test(message.run_id)) {
    return false;
  }
  if (Object.keys(message).sort().join(",") !== "ok,run_id,sessions") return false;
  if (Object.keys(message.sessions ?? {}).sort().join(",") !== "expired,foreign,owner") return false;
  return ["owner", "foreign", "expired"].every((role) => {
    const session = message.sessions[role];
    if (Object.keys(session ?? {}).join(",") !== "session_token") return false;
    const credential = session.session_token;
    return typeof credential === "string" && token.test(credential);
  });
}

export const test = base.extend({
  browser: [
    async ({}, use) => {
      const browser = await chromium.launch(edgeLaunchOptions(process.env));
      try {
        await use(browser);
      } finally {
        await browser.close();
      }
    },
    { scope: "worker" },
  ],
  page: async ({ page }, use, testInfo) => {
    const csrfStatuses = [];
    const captureCsrfStatus = (response) => {
      try {
        const responseUrl = new URL(response.url());
        if (
          testInfo.title === "authenticated dashboard, workspace, and empty history load" &&
          responseUrl.pathname === "/auth/csrf" &&
          responseUrl.hostname === "localhost" &&
          [5175, 8000].includes(Number(responseUrl.port)) &&
          csrfStatuses.length < 20
        ) {
          const status = response.status();
          if (Number.isInteger(status) && status >= 100 && status <= 599) {
            csrfStatuses.push(status);
          }
        }
      } catch {
        // Ignore malformed response metadata; diagnostics remain unavailable for it.
      }
    };
    page.on("response", captureCsrfStatus);
    try {
      await use(page);
    } finally {
      page.off("response", captureCsrfStatus);
      if (testInfo.title === "authenticated dashboard, workspace, and empty history load") {
        testInfo.annotations.push({
          type: "prooftest-safe-csrf-statuses",
          description: JSON.stringify(csrfStatuses),
        });
      }
    }
  },
});

export { expect };
