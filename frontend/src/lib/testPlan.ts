import { traceRequirements } from "./requirements.ts";

type Scenario = {
  requirement: string;
  input: string;
  expected: string;
  kind: string;
};
export function generateCases(brief: string, source: string): Scenario[] {
  const scenarios: Scenario[] = [];
  function add(
    requirement: string,
    kind: string,
    input: string,
    expected: string,
  ) {
    scenarios.push({ requirement, kind, input, expected });
  }
  for (const requirement of brief
    .split(/\r?\n/)
    .map((x) => x.trim())
    .filter(Boolean)
    .slice(0, 20)) {
    if (/^(include|exclude):\s*.+/i.test(requirement)) continue;
    const example = /^(.+?)\s*=>\s*(.+)$/.exec(requirement);
    if (example) {
      add(requirement, "Example", example[1].trim(), example[2].trim());
      continue;
    }
    // Candidate inputs only. A business rule never supplies an output by itself.
    const before=scenarios.length;
    const points=new Set<number>();
    function around(raw:string){
      if(!/^-?\d+$/.test(raw))return;
      const n=Number(raw);
      if(Number.isSafeInteger(n)&&Math.abs(n)<Number.MAX_SAFE_INTEGER){
        for(const v of [n-1,n,n+1])points.add(v);
      }
    }
    const range=/\b(?:between|from)\s+(-?\d+)\s+(?:and|to)\s+(-?\d+)(?!\d|\.\d|,\d)/i.exec(requirement);
    if(range){around(range[1]);around(range[2]);}
    const thresholds=/(?:\b(?:above|below|exceeds?|at least|at most|greater than|less than|minimum|maximum|min|max|limit)(?:\s+(?:balance|value|of|is|amount|age)){0,3}|[<>]=?)\s*[:=]?\s*[₹$€]?\s*(-?\d+)(?!\d|\.\d|,\d)/gi;
    for(const match of requirement.matchAll(thresholds)){
      if(points.size>=6)break;
      around(match[1]);
    }
    for(const x of points)add(requirement,"Boundary",String(x),"Specify the expected result");
    for(const [pattern,value] of [[/\bnegative\b/i,"-1"],[/\bzero\b/i,"0"],[/\bempty\b/i,'""']] as const){
      if(pattern.test(requirement)&&!points.has(Number(value)))add(requirement,"Edge case",value,requirement);
    }
    if(scenarios.length===before){
      if(/\binvalid\b/i.test(requirement))add(requirement,"Edge case","invalid input",requirement);
      else add(requirement,"Behavior","Supply a representative input",requirement);
    }
  }
  if (!scenarios.length && !brief.trim()) {
    const match = /\b([a-z_]\w*)\s*(?:<=?|>=?)\s*(-?\d+)\b(?!\.)/i.exec(source);
    if (match && Math.abs(Number(match[2])) < Number.MAX_SAFE_INTEGER) {
      for (const delta of [-1, 0, 1])
        add(
          "Candidate comparison in source",
          "Boundary",
          match[1] + " = " + (Number(match[2]) + delta),
          "Specify the expected result",
        );
    } else {
      add(
        "Normal behavior",
        "Baseline",
        "Supply a valid input",
        "Specify the expected result",
      );
      add(
        "Input validation",
        "Edge case",
        "Empty input",
        "Specify expected handling",
      );
    }
  }
  return scenarios;
}

export function compareText(brief: string, original: string, draft: string) {
  const text = brief
    .split(/\r?\n/)
    .filter((line) => /^(include|exclude):\s*.+/i.test(line.trim()))
    .join("\n");
  if (!text) return [];
  const before = traceRequirements(text, original);
  return traceRequirements(text, draft).map((row, i) => ({
    requirement: row.label,
    original: before[i].status,
    draft: row.status,
  }));
}
