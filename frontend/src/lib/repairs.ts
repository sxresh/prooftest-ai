import type { FindingResponse } from "./api.ts";

export const languages: Record<string, string> = {
  py:"Python",java:"Java",cpp:"C++",c:"C",js:"JavaScript",ts:"TypeScript",go:"Go",
  cc:"C++",cxx:"C++",hpp:"C++",h:"C",jsx:"JavaScript",mjs:"JavaScript",tsx:"TypeScript"
};
export const formats = Object.keys(languages).map(ext=>"."+ext).join(",");
export function language(file:string){
  const ext=file.split(".").pop() ?? "";
  return file.includes(".") && Object.hasOwn(languages,ext) ? languages[ext] : "";
}
export function defaultFile(){
  try {
    const ext=localStorage.getItem("pt.defaultExtension") || "py";
    return Object.hasOwn(languages,ext) ? (ext==="java"?"Main":"main")+"."+ext : "main.py";
  } catch {return "main.py"}
}

const tips:Record<string,[string,string]>={
  F401:["This import is never referenced. Remove it if you do not rely on its side effects, or use the imported name.","import math\narea = math.pi * radius ** 2"],
  F821:["This name has no visible definition. Check its spelling or supply it as a parameter before using it.","def greet(name):\n    print(name)"],
  F841:["A local variable holds a result that is never read. Use the value or remove the assignment while preserving any side effects.","total = sum(scores)\nreturn total"],
  I001:["Imports are out of order or missing a blank line. Keep related imports together and separate them from the program.","import math\nimport os\n\n\ndef main(): ..."],
  AST100:["The function has no explanation for callers. Add a short string directly under the function header describing its purpose.",'def double(n):\n    """Return twice the input."""\n    return n * 2'],
  E711:["Compare with None using identity. Equality can run a custom comparison.","if value is None:\n    return"],
  "PY-SYNTAX":["Python cannot parse this statement. Look at the marked line and the line before it for a missing colon, bracket or indentation.","if ready:\n    print('Ready')"],
  "JS-EQUALITY":["Loose equality can convert types. Strict equality keeps a number distinct from a string.","0 === '0'  // false"],
  "C-BOUNDS":["The destination has a fixed capacity. Limit the number of bytes written, including the terminator.",'snprintf(buf, sizeof buf, "%s", input);'],
  "EMPTY-CATCH":["An empty handler hides failures. Pass the exception to a caller that can respond.","catch (Exception e) { throw new RuntimeException(e); }"],
  "ZERO-DIVISOR":["The denominator is zero. Check it before dividing or choose a valid denominator.","10 / 2"],
};
export function explain(f:FindingResponse):[string,string]{
  const lang=language(f.file_path);
  if(f.rule_id==="EMPTY-CATCH" && lang!=="Java")return [tips["EMPTY-CATCH"][0],"catch (error) { throw error; }"];
  if(f.rule_id==="TS-MISSING" && f.title==="Missing }")return ["An opening brace starts a block. Add a closing brace after the last statement so the parser knows where the block ends.",lang==="Go"?"func main() {\n    println(42)\n}":"if (ready) { run(); }"];
  if(f.rule_id==="TS-MISSING" && f.title==="Missing ;")return ["The statement needs a semicolon at the end. Without it, the parser may read the next line as part of the same statement.",lang==="Java"?"System.out.println(total);":"return 0;"];
  if(f.rule_id==="JS-EQUALITY" && lang==="TypeScript")return ["A loose comparison may convert values before comparing. Use strict equality or inequality when both values should have the same type.",'const state: string = "ready";\nif (state !== "ready") { console.log("Wait"); }'];
  if(Object.hasOwn(tips,f.rule_id)) return tips[f.rule_id];
  const example:Record<string,string>={Java:"int total = 1;",C:"int total = 1;","C++":"int total = 1;",Go:"total := 1",JavaScript:"const total = 1;",TypeScript:"const total: number = 1;"};
  if(f.rule_id.startsWith("TS-"))return [f.message,example[lang]];
  return [f.message,"Check line "+f.line_start+" in "+f.file_path+" and re-run analysis after editing."];
}

export function propose(source:string,findings:FindingResponse[]){
  const lines=source.split("\n");
  for(const f of [...findings].sort((a,b)=>b.line_start-a.line_start || b.column_start-a.column_start)){
    const i=f.line_start-1;
    const line=lines[i];
    if(line===undefined) continue;
    const chars=Array.from(line), pos=f.column_start-1;
    if(f.rule_id==="TS-MISSING" && /^Missing [;)}\],:]$/.test(f.title)){
      chars.splice(pos,0,f.title.slice(-1));lines[i]=chars.join("");
    }
    if(f.rule_id==="JS-EQUALITY" && ["==","!="].includes(chars.slice(pos,pos+2).join(""))){
      chars.splice(pos+2,0,"=");lines[i]=chars.join("");
    }
    if(f.rule_id==="F401" && /^import [\w.]+\s*$/.test(line))lines[i]="";
    if(f.rule_id==="F841" && /^\s+\w+\s*=\s*(?:\d+|True|False|None)\s*$/.test(line))lines[i]=line.match(/^\s*/)?.[0]+"pass";
    if(f.rule_id==="PY-SYNTAX" && /expected ':'/.test(f.message) && !line.includes("#"))lines[i]=line.trimEnd()+":";
    if(f.rule_id==="E711")lines[i]=line.replace(/==\s*None\b/,"is None").replace(/!=\s*None\b/,"is not None");
    if(f.rule_id==="AST100"){
      const m=line.match(/^(\s*)(?:async )?def (\w+)\(.*\).*:\s*$/);
      const indent=lines[i+1]?.match(/^\s+/)?.[0];
      if(m && indent && indent.length>m[1].length){
        const words=m[2].replaceAll("_"," ").trim();
        if(words)lines[i]+='\n'+indent+'"""'+words[0].toUpperCase()+words.slice(1)+'."""';
      }
    }
  }
  return lines.join("\n");
}
