import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const source = path => readFileSync(new URL("../src/" + path, import.meta.url), "utf8");

test("workspace shortcuts target the public demo and questions", () => {
  for (const [section, component] of [["how-it-works", "Workflow"], ["faq", "Questions"]]) {
    assert.ok(source("components/Guide.tsx").includes('href="/#' + section + '"'));
    assert.ok(source("components/" + component + ".tsx").includes('id="' + section + '"'));
  }
});
