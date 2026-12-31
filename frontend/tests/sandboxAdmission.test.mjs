import test from "node:test";
import assert from "node:assert/strict";
import { ApiRequestError } from "../src/lib/api.ts";
import { withSandboxAdmission } from "../src/lib/autoRepair.ts";

for (const [code, delay] of [["busy", 5000], ["sandbox_quota", 61000]]) {
  test("one bounded retry for " + code, async () => {
    let calls = 0;
    const delays = [];
    const run = async () => {
      if (++calls === 1) throw new ApiRequestError("retry", 429, code);
      return "pass";
    };
    const result = await withSandboxAdmission(run, () => true, () => {}, async ms => delays.push(ms));
    assert.equal(result, "pass");
    assert.deepEqual(delays, [delay]);
    assert.equal(calls, 2);
  });
}

test("a changed draft cancels queued work", async () => {
  let current = true, calls = 0;
  const run = async () => { calls++; throw new ApiRequestError("retry", 429, "busy"); };
  assert.equal(await withSandboxAdmission(run, () => current, () => {}, async () => {current=false;}), undefined);
  assert.equal(calls, 1);
});

test("provider quota and uncertain outcomes are never replayed", async () => {
  for (const [status, code] of [[429,"ai_capacity"], [503,"sandbox_unavailable"],[403,"disabled"]]) {
    let calls = 0;
    const run = async () => { calls++; throw new ApiRequestError("stop",status,code); };
    await assert.rejects(withSandboxAdmission(run, () => true, () => {}, async () => {}));
    assert.equal(calls, 1);
  }
});

test("queue updates and submits a ready ticket once", async (t) => {
  const {runPythonTests} = await import("../src/lib/api.ts");
  const requests = [];
  const replies = [{state:"waiting",ticket:"a",position:2},{state:"ready",ticket:"a",position:1},{results:[],draft_sha256:"digest"}];
  t.mock.method(globalThis,"fetch",async (path,init)=>{
    requests.push(JSON.parse(init.body));
    return Response.json(replies.shift());
  });
  const messages=[];
  const result = await runPythonTests("id","token","draft",[],true,()=>true,m=>messages.push(m));
  assert.equal(result.draft_sha256,"digest");
  assert.match(messages[0],/position 2/);
  assert.deepEqual(requests[1],{ticket:"a",action:"poll"});
  assert.equal(requests[2].ticket,"a");
});

test("stopped wait cancels without submitting again", async (t) => {
  const {runPythonTests} = await import("../src/lib/api.ts");
  const requests=[];
  t.mock.method(globalThis,"fetch",async (path,init)=>{
    requests.push(JSON.parse(init.body));
    return Response.json({state:"waiting",ticket:"b",position:1});
  });
  await assert.rejects(runPythonTests("id","token","draft",[],false,()=>false),/cancelled/);
  assert.deepEqual(requests[1],{ticket:"b",action:"cancel"});
  assert.equal(requests.length,2);
});
