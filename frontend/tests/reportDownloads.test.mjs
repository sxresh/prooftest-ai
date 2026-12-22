import assert from "node:assert/strict";
import { test } from "node:test";
import { isPersistedAnalysisId, saveReportBlob } from "../src/lib/reportDownloads.ts";

test("accepts only persistent analysis identifier shapes", () => {
  assert.equal(isPersistedAnalysisId("an_12345678-1234-5678-1234-567812345678"), true);
  assert.equal(isPersistedAnalysisId(""), false);
  assert.equal(isPersistedAnalysisId("memory-only"), false);
  assert.equal(isPersistedAnalysisId(null), false);
});

test("creates a browser download and revokes its object URL afterward", () => {
  const events = [];
  const anchor = {
    click() { events.push("click"); },
    remove() { events.push("remove"); },
  };
  let revokeLater;
  let revokeDelay;
  const environment = {
    document: {
      body: { appendChild(element) { events.push("append"); assert.equal(element, anchor); } },
      createElement(tagName) { assert.equal(tagName, "a"); return anchor; },
    },
    url: {
      createObjectURL(blob) { events.push("create"); assert.ok(blob instanceof Blob); return "blob:report"; },
      revokeObjectURL(url) { events.push(`revoke:${url}`); },
    },
    schedule(callback, delay) { revokeLater = callback; revokeDelay = delay; },
  };

  saveReportBlob(new Blob(["report"]), "prooftest-analysis-an_12345678-1234-5678-1234-567812345678.pdf", environment);

  assert.equal(anchor.href, "blob:report");
  assert.equal(anchor.download, "prooftest-analysis-an_12345678-1234-5678-1234-567812345678.pdf");
  assert.deepEqual(events, ["create", "append", "click", "remove"]);
  assert.equal(revokeDelay, 1000);
  revokeLater();
  assert.deepEqual(events, ["create", "append", "click", "remove", "revoke:blob:report"]);
});

test("revokes an object URL and removes the link if starting the download fails", () => {
  const events = [];
  const environment = {
    document: {
      body: { appendChild() {} },
      createElement() { return { click() { throw new Error("browser detail"); }, remove() { events.push("remove"); } }; },
    },
    url: {
      createObjectURL() { return "blob:failed"; },
      revokeObjectURL(url) { events.push(`revoke:${url}`); },
    },
    schedule() { assert.fail("failed downloads must not schedule delayed cleanup"); },
  };

  assert.throws(() => saveReportBlob(new Blob(["report"]), "report.pdf", environment), {
    message: "The report could not be downloaded.",
  });
  assert.deepEqual(events, ["revoke:blob:failed", "remove"]);
});
