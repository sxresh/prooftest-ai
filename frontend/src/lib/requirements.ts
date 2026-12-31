export function traceRequirements(input: string, source: string) {
  const lines = source.split(/\r\n?|\n/);
  return input
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean)
    .map((label) => {
      const rule = /^(include|exclude):\s*(.+)$/i.exec(label);
      const terms = rule
        ? [rule[2]]
        : [...new Set(label.match(/[A-Za-z_]\w{2,}/g) ?? [])]
            .filter(
              (t) =>
                !/^(the|and|for|must|should|this|that|with|from|when|have|not|are|can)$/i.test(
                  t,
                ),
            )
            .slice(0, 8);
      const matches: number[] = [];
      for (let i = 0; i < lines.length && matches.length < 4; i++) {
        if (terms.some((term) => lines[i].includes(term))) matches.push(i + 1);
      }
      const status = !rule
        ? "Review behavior"
        : (rule[1].toLowerCase() === "include") === Boolean(matches.length)
          ? "Text check passed"
          : "Text mismatch";
      return { label, status, matches };
    });
}
