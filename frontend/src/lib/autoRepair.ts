import {compareText} from "./testPlan.ts";
import {
  ApiRequestError,
  createAnalysis,
  requestGemini,
  runPythonTests,
  type PythonOutcome,
} from "./api.ts";

export async function withSandboxAdmission<T>(
  run: () => Promise<T>,
  active: () => boolean,
  notify: (message: string) => void,
  sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)),
): Promise<T | undefined> {
  try {
    return await run();
  } catch (error) {
    if (!(error instanceof ApiRequestError && error.status === 429 &&
        (error.code === "busy" || error.code === "sandbox_quota"))) throw error;
    if (!active()) return;
    const seconds = error.code === "busy" ? 5 : 61;
    notify("Sandbox at capacity. Retrying once in " + seconds + " seconds.");
    await sleep(seconds * 1000);
    if (!active()) return;
    notify("Retrying sandbox tests…");
    return run();
  }
}

type Case = { stdin: string; expected: string };
export type Version = {
  code: string;
  results: PythonOutcome[];
  digest: string;
  round: number;
};
export type Round = {
  round: number;
  decision: string;
  passed?: number;
  explanation?: string;
  brokenTextRules?: string[];
  regressions?: number[];
  fixed?: number[];
};
export type Progress = { best: Version; rounds: Round[]; message: string };
const passed = (v: Version) =>
  v.results.filter((r) => r.status === "passed").length;
export function repairExplanation(before: Version, after: Version, ai: string, caseNumbers?:number[]) {
  const i = before.results.findIndex((r, index) =>
    r.status === "mismatch" && after.results[index]?.status === "passed");
  if (i < 0) return ai;
  const oldOutput = before.results[i].stdout;
  const newOutput = after.results[i].stdout;
  if (oldOutput === undefined || newOutput === undefined ||
      oldOutput.length > 120 || newOutput.length > 120) return ai;
  const observed = "Case " + (caseNumbers?.[i] ?? i + 1) + " output changed from " +
    JSON.stringify(oldOutput.replace(/\n$/, "")) + " to " +
    JSON.stringify(newOutput.replace(/\n$/, "")) + ", matching the expected result.";
  const source = before.code.trim();
  for (const [from, to] of [[">=", ">"], ["<=", "<"], [">", ">="], ["<", "<="]]) {
    const pos = source.indexOf(from);
    if (pos >= 0 && source.replace(from, to) === after.code.trim()) {
      return "The comparison changed from " + from + " to " + to +
        (to.length === 1 ? ", excluding equality. " : ", including equality. ") + observed;
    }
  }
  return observed + " Gemini explanation (unverified) — " + ai;
}

export function choose(current: Version, candidate: Version) {
  if (candidate.results.length !== current.results.length)
    throw Error("Incomplete results");
  if (
    current.results.some(
      (r, i) =>
        r.status === "passed" && candidate.results[i].status !== "passed",
    )
  )
    return "Regression rejected";
  return passed(candidate) > passed(current) ? "Improved" : "No improvement";
}

export async function repairPython(
  initial: Version,
  input: Case[],
  analysisId: string,
  csrf: string,
  notify: (progress: Progress) => void,
  active: () => boolean,
  api = { createAnalysis, requestGemini, runPythonTests },
  extension = "py",
  queueStatus?: (message:string)=>void,
  approvedRequirements = "",
  localRequirements = approvedRequirements,
  caseNumbers = input.map((_,i)=>i+1),
) {
  if (!input.length || input.length!==initial.results.length) throw Error("Incomplete baseline");
  const cases = input.map(({stdin,expected}) => Object.freeze({stdin,expected}));
  Object.freeze(cases);
  let best = initial;
  const rounds: Round[] = [];
  const seen = new Set([initial.code.trim()]);
  const publish = (message: string) => {
    if (active()) notify({ message, best, rounds: [...rounds] });
  };
  for (
    let round = 1;
    round <= 3 && active() && passed(best) < cases.length;
    round++
  ) {
    const evidence = JSON.stringify({
      requirements: approvedRequirements.trim() || undefined,
      attempt: round,
      previousDecision: rounds.at(-1)?.decision,
      tests: cases.map((c, i) => ({ ...c, status: best.results[i].status })),
    });
    if (
      new TextEncoder().encode(evidence).length > 2000 ||
      new TextEncoder().encode(best.code).length > 6144
    ) {
      publish(
        "Repair stopped. Limit the draft to 6 KiB and the test data including metadata to 2,000 bytes.",
      );
      return;
    }
    try {
      publish("Attempt " + round + " of 3 · Checking source");
      const report = await api.createAnalysis(
        {
          source: {
            kind: "text",
            filename: extension === "java" ? "Main.java" : "repair." + extension,
            source_text: best.code,
          },
          include_ai_explanation: false,
        },
        csrf,
      );
      if (!active()) return;
      publish("Attempt " + round + " of 3 · Asking Gemini");
      const review = await api.requestGemini(
        report.analysis_id,
        best.code,
        csrf,
        evidence,
        true,
      );
      if (!active()) return;
      const code = review.corrected_code;
      if (!code.trim() || seen.has(code.trim())) {
        rounds.push({ round, decision: "No distinct correction" });
        break;
      }
      seen.add(code.trim());
      if (
        !review.check ||
        review.check.incomplete ||
        review.check.truncated ||
        new TextEncoder().encode(code).length > 6144
      ) {
        rounds.push({
          round,
          decision: "Incomplete static check or oversized draft",
        });
        break;
      }
      publish(
        "Attempt " + round + " of 3 · Testing all " + cases.length + " cases",
      );
      const test = () =>
        api.runPythonTests(analysisId, csrf, code, cases, true, active, queueStatus);
      const batch = await withSandboxAdmission(test, active, publish);
      if (!batch || !active()) return;
      const candidate = {
        round,
        code,
        digest: batch.draft_sha256,
        results: batch.results,
      };
      if (candidate.results.length!==cases.length) throw Error("Incomplete retest");
      const regressions=best.results.flatMap((r,i)=>r.status==="passed" && candidate.results[i].status!=="passed"?[i+1]:[]);
      const fixed=best.results.flatMap((r,i)=>r.status!=="passed" && candidate.results[i].status==="passed"?[i+1]:[]);
      const brokenTextRules=compareText(localRequirements,best.code,candidate.code)
        .filter(c=>c.original==="Text check passed" && c.draft==="Text mismatch")
        .map(c=>c.requirement);
      const blocked = candidate.results.some((r) => r.status === "blocked");
      const decision = blocked
        ? "Blocked by local policy"
        : brokenTextRules.length ? "Regression rejected" : choose(best, candidate);
      rounds.push({
        round,
        decision,
        passed: passed(candidate),
        regressions, fixed, brokenTextRules,
        explanation: repairExplanation(best, candidate, review.explanation,caseNumbers),
      });
      if (blocked) break;
      if (decision !== "Improved") {
        if (extension === "py") break;
        continue;
      }
      best = candidate;
      publish("Improved code saved in this tab");
    } catch (e) {
      rounds.push({ round, decision: "Stopped" });
      publish(
        e instanceof ApiRequestError
          ? e.message
          : "Repair failed. Previous results retained.",
      );
      return;
    }
  }
  publish(
    passed(best) === cases.length
      ? "All supplied cases passed."
      : rounds.length === 3
        ? "Attempt limit reached."
        : "Stopped without further improvement.",
  );
}
