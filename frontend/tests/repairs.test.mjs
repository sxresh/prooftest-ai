import test from "node:test";
import assert from "node:assert/strict";
import {language, propose, explain} from "../src/lib/repairs.ts";

test("source types use an explicit allowlist",()=>{
  for(const suffix of ["py","java","c","cpp","go","js","ts","tsx","jsx","hpp"]) assert.ok(language("file."+suffix));
  for(const file of ["x.exe","x.zip","x.constructor","x.py.bin","py"]) assert.equal(language(file),"");
});

test("proposals apply from right to left and respect Unicode columns",()=>{
  const issue = {rule_id:"JS-EQUALITY",line_start:1};
  assert.equal(propose("π == b != c",[{...issue,column_start:3},{...issue,column_start:8}]),"π === b !== c");
  assert.equal(propose("int x = 1",[{rule_id:"TS-MISSING",title:"Missing ;",line_start:1,column_start:10}]),"int x = 1;");
});

test("Python repairs keep uncertain values for human review",()=>{
  const issue = {rule_id:"F821",file_path:"main.py",line_start:2,column_start:7};
  assert.equal(propose("import os\nprint(name)",[{...issue,rule_id:"F401",line_start:1},issue]),"\nprint(name)");
  assert.match(explain(issue)[1],/def greet/);
  assert.equal(propose("if ok\n    work()",[{...issue,line_start:1,rule_id:"PY-SYNTAX",message:"expected ':'"}]),"if ok:\n    work()");
});
