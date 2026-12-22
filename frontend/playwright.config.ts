import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { defineConfig } from "@playwright/test";

const artifactRoot =
  process.env.PROOFTEST_E2E_ARTIFACT_DIR ?? mkdtempSync(join(tmpdir(), "prooftest-playwright-"));

export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.spec.mjs",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 45_000,
  expect: { timeout: 10_000 },
  reporter: "./e2e/sanitized-reporter.mjs",
  outputDir: join(artifactRoot, "test-results"),
  use: {
    baseURL: "http://localhost:5175",
    browserName: "chromium",
    channel: "msedge",
    headless: true,
    acceptDownloads: true,
    screenshot: "off",
    trace: "off",
    video: "off",
    actionTimeout: 10_000,
    navigationTimeout: 15_000,
  },
});
