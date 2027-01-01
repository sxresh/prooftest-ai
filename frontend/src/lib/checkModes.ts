export type CheckMode = "quick" | "rules" | "tests";

export function supportsTestPlan(filename: string) {
  return /\.(py|java|c|cpp|cc|cxx|js|mjs|ts|go)$/i.test(filename);
}

export function testLabel(statuses: readonly string[], selected: number) {
  if (!statuses.length) return "Not run";
  const passed = statuses.filter(s => s === "passed").length;
  const failed = statuses.filter(s => s === "mismatch").length;
  const incomplete = Math.max(selected, statuses.length) - passed - failed;
  return [passed + " passed", failed && failed + " failed", incomplete && incomplete + " incomplete"]
    .filter(Boolean).join(" · ");
}
