import test from "node:test";
import assert from "node:assert/strict";
import {buildPlan, evidence, planWarning, describeFailure} from "../src/lib/verification.ts";
import {runPythonTests} from "../src/lib/api.ts";

test("range boundaries, currency cutoffs and invalid inputs are suggestions only",()=>{
 const plan=buildPlan("Between 1 and 5\nMinimum balance ₹500\nReject negative or zero","");
 assert.deepEqual(plan.map(r=>r.stdin),["0","1","2","4","5","6","499","500","501","-1","0"]);
 assert.ok(plan.every(r=>!r.selected&&!r.expected));
});
test("explicit examples replace duplicate boundaries and incomplete coverage stays partial",()=>{
 const text="Discount above 100.\n100 => 100\nReject negative input\ninclude: price";
 const plan=buildPlan(text,"");
 assert.equal(plan.length,4);
 const report=evidence(text,"price","value",plan,[{status:"passed"}]);
 assert.deepEqual(report.rules.map(r=>r.status),["Partly tested","Not tested"]);
 assert.equal(report.text[0].draft,"Text mismatch");
 assert.equal(evidence(text,"","",plan,[{status:"timeout"}]).rules[0].status,"Could not verify");
});
test("ambiguous overlaps do not assign the same result to multiple rules",()=>{
 const plan=buildPlan("Above 10\nBelow 10\n10 => 20","");
 assert.equal(plan[0].rule,"");
});
test("blank outputs need confirmation and contradictions block execution",()=>{
 const plan=buildPlan("1 => 3\n1 => 4","");
 assert.match(planWarning(plan),/different outputs/);
 plan[0].selected=false; plan[1].expected="";
 assert.match(planWarning(plan),/no output/);
 plan[1].allowEmpty=true;
 assert.equal(planWarning(plan),"");
});
test("mismatch details distinguish whitespace from calculation errors",()=>{
 assert.match(describeFailure({status:"mismatch",stdout:" 1"},"1"),/spaces/);
 assert.match(describeFailure({status:"mismatch",stdout:"90"},"100"),/10 too low/);
});
test("malformed or contradictory evidence fails closed",async t=>{
 const reports=[[],[{status:"passed",stdout:"2"}],[{status:"mismatch",stdout:"1"}],[{status:"unknown"}]];
 t.mock.method(globalThis,"fetch",async()=>Response.json({draft_sha256:"abc",results:reports.shift()}));
 while(reports.length)await assert.rejects(runPythonTests("id","token","source",[{stdin:"",expected:"1"}]),/inconsistent/);
});
