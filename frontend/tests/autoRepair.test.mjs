import test from "node:test";
import assert from "node:assert/strict";
import { repairPython, repairExplanation } from "../src/lib/autoRepair.ts";

const outcomes = (s) =>
  Array.from(s, (c) => ({
    status: c === "1" ? "passed" : "mismatch",
    stdout: "private-output",
  }));
async function scenario(first, rounds, extension="py", brief) {
  let calls = 0,
    batches = 0,
    last;
  const input = Array.from(first, (_, i) => ({
    stdin: String(i),
    expected: String(i + 1),
  }));
  const initial = {
    round: 0,
    code: "initial",
    digest: "original",
    results: outcomes(first),
  };
  const api = {
    async createAnalysis({source}) {
      assert.equal(source.filename, extension==="java"?"Main.java":"repair."+extension);
      return { analysis_id: "an_" + (calls + 1) };
    },
    async requestGemini(id, source, csrf, evidence, repair) {
      calls++;
      assert.equal(JSON.parse(evidence).requirements, brief);
      assert.equal(id, "an_" + calls);
      assert.equal(repair, true);
      assert.ok(!evidence.includes("private-output"));
      const spec = rounds[calls - 1];
      if (spec === "error") throw Error("provider");
      return {
        corrected_code: spec === "duplicate" ? source : "candidate" + calls,
        check: { incomplete: spec === "partial", truncated: false },
      };
    },
    async runPythonTests(id, csrf, source, cases, automated) {
      batches++;
      assert.deepEqual(cases, input);
      assert.equal(automated, true);
      return {
        draft_sha256: "digest" + calls,
        results: outcomes(rounds[calls - 1]),
      };
    },
  };
  await repairPython(
    initial,
    input,
    "an_original",
    "test",
    (s) => (last = s),
    () => true,
    api, extension, undefined, brief,
  );
  return { calls, batches, ...last };
}
test("approved intent accompanies fixed cases on every repair", async () => {
  const r = await scenario("00", ["10", "11"], "py", "Only discount above 100");
  assert.equal(r.calls, 2);
});
test("passing baseline never invokes Gemini", async () => {
  const r = await scenario("111", []);
  assert.equal(r.calls, 0);
  assert.equal(r.best.round, 0);
});
test("stops on first full pass and keeps cases fixed", async () => {
  const r = await scenario("100", ["110", "111"]);
  assert.equal(r.calls, 2);
  assert.equal(r.batches, 2);
  assert.equal(r.best.digest, "digest2");
});
test("three improvements cannot trigger a fourth call", async () => {
  const r = await scenario("0000", ["1000", "1100", "1110", "1111"]);
  assert.equal(r.calls, 3);
  assert.equal(r.best.round, 3);
  assert.match(r.message, /limit/);
});
test("higher total cannot hide regression", async () => {
  const r = await scenario("1000", ["1100", "0111"]);
  assert.equal(r.best.round, 1);
  assert.equal(r.rounds[1].decision, "Regression rejected");
});
test("no progress keeps baseline", async () => {
  const r = await scenario("100", ["100"]);
  assert.equal(r.best.round, 0);
  assert.equal(r.calls, 1);
});
for (const mode of ["error", "duplicate", "partial"])
  test("retains best on " + mode, async () => {
    const r = await scenario("000", ["100", mode]);
    assert.equal(r.best.digest, "digest1");
    assert.equal(r.batches, 1);
    assert.equal(r.calls, 2);
  });

for (const ext of ["java","c","cpp","go","js","ts"]) {
  test(ext+" retries from best after regression with fixed cases", async () => {
    const r = await scenario("100", ["110","001","111"],ext);
    assert.equal(r.rounds[1].decision,"Regression rejected");
    assert.equal(r.best.round,3);
    assert.equal(r.batches,3);
  });
}

test("verified comparison edit uses measured outputs instead of conflicting prose", () => {
  const first = { code: "if(n>=100)", results: [{ status: "mismatch", stdout: "90" }] };
  const next = { code: "if(n>100)", results: [{ status: "passed", stdout: "100" }] };
  const text = repairExplanation(first, next, "incorrect claim");
  assert.match(text, /excluding equality/);
  assert.match(text, /"90" to "100"/);
  assert.doesNotMatch(text, /incorrect claim/);
});
test("text requirement regression cannot win on a larger number of passing cases", async () => {
 const result=await scenario("00",["11"],"py","include: initial");
 assert.equal(result.best.round,0);
 assert.deepEqual(result.rounds[0].brokenTextRules,["include: initial"]);
});
test("regression evidence preserves previously passing case IDs",async()=>{
 const result=await scenario("100",["011"]);
 assert.deepEqual(result.rounds[0].regressions,[1]);
 assert.deepEqual(result.rounds[0].fixed,[2,3]);
 assert.equal(result.best.round,0);
});
