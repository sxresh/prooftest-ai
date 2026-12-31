import {useState} from "react";
import {FileCode2,ScanLine,BookOpen,Download} from "lucide-react";

const steps=[
 {icon:FileCode2,title:"Open a file or ZIP",body:"Paste code or select a UTF-8 file from a ZIP. Add requirements and review one file at a time. Per file: 2 MiB, 50,000 lines maximum.",label:"INPUT   /   price.js",code:"const price = 42;\nif (price == '42') {\n  showPrice(price);\n}"},
 {icon:ScanLine,title:"Inspect the source",body:"Python AST parses the source and Ruff checks code quality. Tree-sitter checks six other languages. During static analysis your file is never imported or executed. Sandbox draft tests require separate approval.",label:"WARNING   /   LINE 2",code:"if (price == '42') {\n          ^^\nJS-EQUALITY · Loose comparison"},
 {icon:BookOpen,title:"Understand the code",body:"Open a finding to see what went wrong. Here, JavaScript converts a string before comparing it with a number. Choose the intended type before switching to strict equality.",label:"REVIEW   /   PROPOSED EDIT",code:"− if (price == '42') {\n+ if (price === 42) {"},
 {icon:Download,title:"Recheck and export",body:"Edit the draft and run the checks again. Save the source or a code PDF. Reopen findings in History and download PDF, HTML, JSON or SARIF reports.",label:"REVIEWED EXAMPLE   /   price.js",code:"const price = 42;\nif (price === 42) {\n  showPrice(price);\n}"},
];
export function Workflow(){
 const [active,setActive]=useState(0);
 const current=steps[active];
 return <section className="pt-section public-wrap" id="how-it-works">
  <p className="eyebrow">HOW IT WORKS</p><h2>From a file to a reviewed fix</h2>
  <div className="pt-flow">
   <div>{steps.map(({icon:Icon,title,body},i)=><button key={title} aria-pressed={i===active} onClick={()=>setActive(i)}><Icon size={20}/><span><strong>0{i+1} · {title}</strong><small>{body}</small></span></button>)}</div>
   <div className="pt-sample" aria-live="polite"><span>Interactive example</span><div>{current.label}</div><pre>{current.code}</pre>
   <button onClick={()=>setActive((active+1)%steps.length)}>{active===3?"Restart example":"Next step"} →</button></div>
  </div>
 </section>
}
