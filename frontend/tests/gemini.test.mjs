import test from "node:test";
import assert from "node:assert/strict";
import { requestGemini } from "../src/lib/api.ts";

test("Gemini review uses the authenticated backend without a provider key",async t=>{
  const result={explanation:"End the statement", example:"return 0;", corrected_code:"return 0;",check:{remaining:0,truncated:false,incomplete:false,issues:[]}};
  t.mock.method(globalThis,"fetch",async (url,init)=>{
    assert.equal(url,"/api/v1/analyses/gemini");
    assert.equal(init.credentials,"include");
    assert.equal(init.headers["X-CSRF-Token"],"test-token");
    assert.equal(init.headers["x-goog-api-key"],undefined);
    assert.deepEqual(JSON.parse(init.body),{analysis_id:"an_sample",source:"return 0",consent:true});
    return Response.json(result);
  });
  assert.deepEqual(await requestGemini("an_sample","return 0","test-token"),result);
});
