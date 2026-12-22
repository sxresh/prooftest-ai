import assert from "node:assert/strict";
import test from "node:test";
import {
  browserEnvironment,
  edgeLaunchOptions,
  isValidProvisionMessage,
  sessionCookieOptions,
} from "../e2e/fixtures.mjs";

test("browser environment excludes E2E IPC capability values", () => {
  const source = {
    PATH: "local-path",
    SYSTEMROOT: "windows-root",
    PROOFTEST_E2E_IPC_PORT: "ephemeral-port",
    PROOFTEST_E2E_IPC_KEY: "test-only-capability",
    PROOFTEST_E2E_PIPE_NAME: "local-pipe-name",
    PROOFTEST_E2E_RUN_ID: "non-secret-run-id",
    PROOFTEST_E2E_SESSION_TOKEN: "test-only-session-value",
  };

  const result = browserEnvironment(source);

  assert.deepEqual(result, { PATH: "local-path", SYSTEMROOT: "windows-root" });
  assert.equal(source.PROOFTEST_E2E_IPC_KEY, "test-only-capability");
  assert.equal("PROOFTEST_E2E_SESSION_TOKEN" in result, false);
  assert.equal("PROOFTEST_E2E_PIPE_NAME" in result, false);
  assert.equal("PROOFTEST_E2E_RUN_ID" in result, false);
});

test("Edge launch uses the validated runner path without exposing it to the browser", () => {
  const executablePath = String.raw`C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`;
  const options = edgeLaunchOptions({
    PATH: "local-path",
    PROOFTEST_E2E_EDGE_EXECUTABLE: executablePath,
    PROOFTEST_E2E_PIPE_NAME: "private-pipe",
  });

  assert.equal(options.channel, "msedge");
  assert.equal(options.executablePath, executablePath);
  assert.equal(options.headless, true);
  assert.deepEqual(options.env, { PATH: "local-path" });
  assert.equal("PROOFTEST_E2E_EDGE_EXECUTABLE" in options.env, false);
});

test("Edge launch rejects missing or relative executable paths", () => {
  assert.throws(() => edgeLaunchOptions({}), /verified Microsoft Edge executable/u);
  assert.throws(
    () => edgeLaunchOptions({ PROOFTEST_E2E_EDGE_EXECUTABLE: "msedge.exe" }),
    /verified Microsoft Edge executable/u,
  );
});

test("session IPC payload accepts only the expected run and token shapes", () => {
  const valid = {
    ok: true,
    run_id: "9f41bc63-1d8f-46e8-a176-5ba5e3d65011",
    sessions: Object.fromEntries(
      ["owner", "foreign", "expired"].map((role) => [role, { session_token: "A".repeat(43) }]),
    ),
  };

  assert.equal(isValidProvisionMessage(valid), true);
  assert.equal(isValidProvisionMessage({ ...valid, run_id: "invalid" }), false);
  assert.equal(
    isValidProvisionMessage({ ...valid, sessions: { ...valid.sessions, expired: null } }),
    false,
  );
  assert.equal(
    isValidProvisionMessage({
      ...valid,
      sessions: { ...valid.sessions, owner: { session_token: "malformed" } },
    }),
    false,
  );
  assert.equal(
    isValidProvisionMessage({
      ...valid,
      sessions: {
        ...valid.sessions,
        owner: { ...valid.sessions.owner, session_id: "unneeded" },
      },
    }),
    false,
  );
});

test("session cookie keeps secure host-only attributes with one URL scope", () => {
  const options = sessionCookieOptions(
    { session_token: "synthetic-unit-test-token" },
    "http://localhost:5175",
  );

  assert.equal(options.name, "__Host-pt_session");
  assert.equal(typeof options.value, "string");
  assert.equal(options.url, "https://localhost:5175");
  assert.equal("path" in options, false);
  assert.equal("domain" in options, false);
  assert.equal(options.secure, true);
  assert.equal(options.httpOnly, true);
  assert.equal(options.sameSite, "Lax");
});
