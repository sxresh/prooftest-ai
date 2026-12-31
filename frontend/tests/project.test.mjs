import test from "node:test";
import assert from "node:assert/strict";
import { ZipWriter, BlobWriter, TextReader } from "@zip.js/zip.js";
import { readProject } from "../src/lib/projectArchive.ts";
import { traceRequirements } from "../src/lib/requirements.ts";
import { requestGemini } from "../src/lib/api.ts";

async function zip(entries) {
  const w = new ZipWriter(new BlobWriter(), { useWebWorkers: false });
  for (const [name, text, opts] of entries)
    await w.add(name, new TextReader(text), opts);
  return w.close();
}
test("nested project keeps supported paths and ignores hidden and binary assets", async () => {
  const project = await readProject(
    await zip([
      ["src/example.py", "print(1)"],
      [".git/test.py", "ignored"],
      ["logo.png", "asset"],
    ]),
  );
  assert.deepEqual(project, {
    files: [{ path: "src/example.py", text: "print(1)" }],
    skipped: 2,
  });
});
for (const [name, entries] of Object.entries({
  traversal: [["../file.py", "pass"]],
  absolute: [["/file.py", "pass"]],
  duplicate: [
    ["src/F.py", "1"],
    ["src/f.py", "2"],
  ],
  binary: [["a.py", "x\0"]],
  empty: [["a.md", "notes"]],
  symlink: [["a.py", "dest", { unixMode: 0o120777 }]],
  oversized: [["a.py", "a".repeat(2097153)]],
  many: Array.from({ length: 51 }, (_, i) => [i + ".py", "pass"]),
}))
  test("rejects " + name, async () =>
    assert.rejects(readProject(await zip(entries))),
  );
test("rejects invalid archives", async () =>
  assert.rejects(readProject(new Blob(["invalid"]))));
test("reports exact evidence and does not certify behavior", () => {
  assert.deepEqual(
    traceRequirements(
      "include: price\nexclude: print(\nReturn price",
      "a=2\nprice=1\nprint(price)",
    ),
    [
      { label: "include: price", status: "Text check passed", matches: [2, 3] },
      { label: "exclude: print(", status: "Text mismatch", matches: [3] },
      { label: "Return price", status: "Review behavior", matches: [2, 3] },
    ],
  );
});
test("explicit requirements share flag accompanies cloud brief", async (t) => {
  t.mock.method(globalThis, "fetch", async (_, init) => {
    const body = JSON.parse(init.body);
    assert.equal(body.share_requirements, true);
    assert.equal(body.requirements, "return zero");
    return Response.json({});
  });
  await requestGemini("an_sample", "pass", "test", "return zero");
});
