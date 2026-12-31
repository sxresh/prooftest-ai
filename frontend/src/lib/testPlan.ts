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
    const threshold =
      /(?:above|below|exceeds?|at least|at most|greater than|less than|[<>]=?)\s*(-?\d+(?:\.\d+)?)(?![\d.])/i.exec(
        requirement,
      );
    if (
      threshold &&
      Number.isSafeInteger(Number(threshold[1])) &&
      Math.abs(Number(threshold[1])) < Number.MAX_SAFE_INTEGER
    ) {
      const n = Number(threshold[1]);
      for (const x of [n - 1, n, n + 1])
        add(requirement, "Boundary", String(x), "Specify the expected result");
    } else if (/\b(invalid|negative|empty|zero)\b/i.test(requirement)) {
      const value = /\bnegative\b/i.test(requirement)
        ? "-1"
        : /\bzero\b/i.test(requirement)
          ? "0"
          : /\bempty\b/i.test(requirement)
            ? '""'
            : "invalid input";
      add(requirement, "Edge case", value, requirement);
    } else
      add(
        requirement,
        "Behavior",
        "Supply a representative input",
        requirement,
      );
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
