import {useState} from "react";
import {FileCode2,ScanLine,BookOpen,Download} from "lucide-react";

const original = "def withdraw(balance, amount):\n    return balance - amount";
const steps = [
  {icon:FileCode2,title:"Understand the code", body:"Reject negative amounts and withdrawals above the balance. Allow a withdrawal of the full balance.",label:"withdraw.py · Original",code:original},
  {icon:ScanLine,title:"Inspect line 2",body:"The syntax is valid. The function subtracts any amount without checking the balance.",label:"Possible issue · Missing validation",code:"Balance       1,000\nWithdrawal    1,500\nExpected      Rejected\nPredicted     −500"},
  {icon:BookOpen,title:"Compare the change",body:"The draft checks the balance first. It still accepts negative amounts.",label:"Suggested draft · Not verified",code:'def withdraw(balance, amount):\n    if amount > balance:\n        return "Rejected"\n    return balance - amount'},
  {icon:Download,title:"Review the evidence",body:"Three sample cases match. A negative withdrawal still adds money. Zero was not checked.",label:"Illustrative results · No code ran",code:"Amount    Original     Draft\n   300    Pass         Pass\n 1,500    Fail         Pass\n 1,000    Pass         Pass\n  −100    Fail         Fail"},
];

export function Workflow(){
  const [active,setActive]=useState(0);
  const current=steps[active];
  return <section className="pt-section public-wrap" id="how-it-works">
    <p className="eyebrow">HOW IT WORKS · SAMPLE ONLY</p><h2>Can a withdrawal increase your balance?</h2>
    <div className="pt-flow">
      <div>{steps.map(({icon:Icon,title,body},i)=>
        <button key={title} aria-pressed={i===active} onClick={()=>setActive(i)}>
          <Icon size={20}/><span><strong>0{i+1} · {title}</strong><small>{body}</small></span>
        </button>)}</div>
      <div className="pt-sample" aria-live="polite">
        <span>Interactive example</span><div>{current.label}</div><pre>{current.code}</pre>
        <button onClick={()=>setActive((active+1)%steps.length)}>{active===3?"Restart example":"Next step"} →</button>
      </div>
    </div>
    <details className="check-explainer">
      <summary>What does static analysis check?</summary>
      <p>Python AST parses the source and Ruff checks code quality. During static analysis your code is never imported or executed.</p>
      <p>Check one file at a time (2 MiB, 50,000 lines maximum). Testing requires separate approval.</p>
    </details>
  </section>;
}
