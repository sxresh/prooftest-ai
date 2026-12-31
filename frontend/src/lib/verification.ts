import {generateCases, compareText} from "./testPlan.ts";
import type {PythonOutcome} from "./api.ts";

export type PlanRow = {
  kind:string;
  note:string;
  rule:string;
  stdin:string;
  expected:string;
  selected:boolean;
  allowEmpty:boolean;
};
export const emptyRow:PlanRow = {kind:"Custom",note:"",rule:"",stdin:"",expected:"",selected:true,allowEmpty:false};

export function behaviorRules(brief:string) {
  return [...new Set(brief.split(/\r?\n/).map(line=>line.trim()).filter(line=>
    line && !/^(include|exclude):\s*.+/i.test(line) && !/^(.+?)\s*=>\s*(.+)$/.test(line)))];
}

export function buildPlan(brief:string, source:string):PlanRow[] {
  const rules=behaviorRules(brief);
  const generated=generateCases(brief,source);
  const examples=generated.filter(c=>c.kind==="Example");
  const suggestions=generated.filter(c=>c.kind!=="Example");
  const plan:PlanRow[]=examples.map((c,i)=>{
    const matched=[...new Set(suggestions.filter(s=>s.kind==="Boundary" && s.input===c.input).map(s=>s.requirement))];
    return {...emptyRow,kind:c.kind,stdin:c.input,expected:c.expected,selected:i<5,
      rule:matched.length===1?matched[0]:""};
  });
  for(const c of suggestions){
    const rule=rules.includes(c.requirement)?c.requirement:"";
    const stdin=c.kind==="Boundary"?c.input.replace(/^.* = /,""):
      c.kind==="Edge case" && ["0","-1"].includes(c.input)?c.input:"";
    if(c.kind==="Boundary" && plan.some(p=>p.rule===rule && p.stdin===stdin))continue;
    plan.push({...emptyRow,kind:c.kind,note:c.requirement,rule,stdin,selected:false});
  }
  return plan.length?plan:[{...emptyRow,selected:false}];
}

export function planWarning(plan:PlanRow[]) {
  const seen=new Map<string,string>();
  for(const row of plan.filter(p=>p.selected)){
    if(!row.expected && !row.allowEmpty)return "Enter the expected output or confirm that you expect no output.";
    if(seen.has(row.stdin) && seen.get(row.stdin)!==row.expected)
      return "Two selected tests expect different outputs for the same input. Check the examples before running.";
    seen.set(row.stdin,row.expected);
  }
  return "";
}

export function evidence(brief:string,source:string,code:string,plan:PlanRow[],results:PythonOutcome[]){
  let index=0;
  const cases=plan.map((row,i)=>({number:i+1,rule:row.rule,selected:row.selected,
    status:row.selected?results[index++]?.status:undefined}));
  const rules=behaviorRules(brief).map(rule=>{
    const linked=cases.filter(c=>c.rule===rule);
    const passed=linked.filter(c=>c.status==="passed").length;
    const run=linked.filter(c=>c.status).length;
    const status=!run?"Not tested":linked.some(c=>c.status==="mismatch")?"Failed":
      passed<run?"Could not verify":run<linked.length?"Partly tested":"Linked tests passed";
    return {rule,status,passed,run,cases:linked.map(c=>c.number)};
  });
  return {rules,cases,text:compareText(brief,source,code)};
}
export type Evidence=ReturnType<typeof evidence>;

export function describeFailure(result:PythonOutcome,expected:string){
  switch(result.status){
    case "mismatch":{
      const actual=result.stdout??"";
      if(actual.trim()===expected.trim())return "Check spaces and extra line breaks. Only one final newline is ignored.";
      if(actual.toLowerCase().trim()===expected.toLowerCase().trim())return "The letters match but capitalization differs. Check the required output format.";
      const a=Number(actual), b=Number(expected);
      if(actual.trim() && expected.trim() && Number.isSafeInteger(a) && Number.isSafeInteger(b) && a!==b)
        return "The result is "+Math.abs(a-b)+" too "+(a<b?"low":"high")+". Check the calculation and whether the cutoff includes equality.";
      return "The printed result differs from the expected output. Check the rule and the order of printed values.";
    }
    case "compile_error":return "The program could not be built. Check syntax and required declarations before testing again.";
    case "blocked":return "The sandbox blocked this program. Check for unsupported imports or restricted operations.";
    case "timeout":return "The program took too long. Check loops and whether the input is complete.";
    case "runtime_error":return "The program stopped before finishing. Check input formatting and invalid operations.";
    case "resource_limit":return "The program exceeded a resource limit. Check memory use and repeated work.";
    case "output_limit":return "Too much output was produced. Check for repeated prints.";
    case "invalid_output":return "The output could not be read as text. Print plain UTF-8 text.";
    default:return "";
  }
}
