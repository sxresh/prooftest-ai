import {test} from "node:test";
import assert from "node:assert/strict";
import {supportsTestPlan,testLabel} from "../src/lib/checkModes.ts";
test("only runner file types can prepare tests",()=>{
  for(const name of ["main.py","Main.java","a.cpp","a.mjs","a.go"]) assert.ok(supportsTestPlan(name));
  for(const name of ["main.hpp","index.tsx","file.zip","a.py.txt"]) assert.equal(supportsTestPlan(name),false);
});
test("no execution, mismatch and incomplete outcomes stay distinct",()=>{
  assert.equal(testLabel([],3),"Not run");
  assert.equal(testLabel(["passed","mismatch","timeout"],3),"1 passed · 1 failed · 1 incomplete");
  assert.equal(testLabel(["passed"],2),"1 passed · 1 incomplete");
  assert.equal(testLabel(["passed","passed"],2),"2 passed");
});
