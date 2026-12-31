import {useState} from "react";
import type {Evidence} from "../lib/verification";

export function SourceEvidence({source,start,end,column}:{source:string;start:number;end:number;column:number}){
  const [open,setOpen]=useState(false);
  const first=Math.max(1,start-1);
  const lines=open?source.split(/\r\n?|\n/).slice(first-1,Math.min(end+1,start+5)):[];
  return <details className="source-evidence" onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>Show original code · Line {start}, column {column}</summary>
    {open && <pre>{lines.map((line,i)=>{
      const n=first+i;
      return <span key={n} data-hit={n>=start&&n<=end}><b>{n}</b>{line}{"\n"}</span>;
    })}</pre>}
  </details>;
}

export function RequirementEvidence({report,before,changed,openTests}:{
  report:Evidence;before:Evidence;changed:boolean;openTests:()=>void
}){
  const {rules,text}=report;
  if(!rules.length&&!text.length)return null;
  const count=(data:Evidence)=>data.rules.filter(rule=>rule.status==="Linked tests passed").length;
  return <section className="overview-card requirement-proof" aria-label="Requirement evidence">
    {rules.length>0 && <>
      <h2>Requirements · {changed && <span>Before {count(before)}/{rules.length} → </span>}{count(report)}/{rules.length} supported by tests</h2>
      <p>Only linked cases count. A passing example covers that input, not every possible use.</p>
      {rules.map((rule,i)=><button key={rule.rule} className="issue-link" onClick={openTests}>
        <span>{i+1}. {rule.rule}<small>{rule.cases.length?
          "Cases "+rule.cases.join(", ")+" · "+rule.passed+" passed out of "+rule.cases.length:
          "Link a test to this requirement"}</small></span>
        <strong className={rule.status==="Failed"?"fail-text":rule.status==="Linked tests passed"?"pass-text":""}>{rule.status} →</strong>
      </button>)}
    </>}
    {text.length>0 && <>
      <h2>Text checks</h2>
      <p>These include comments and strings. They do not test behavior.</p>
      {text.map((row,i)=><p key={i}><strong>{row.requirement}</strong> · {row.original}{row.original!==row.draft && " → "+row.draft}</p>)}
    </>}
  </section>;
}
