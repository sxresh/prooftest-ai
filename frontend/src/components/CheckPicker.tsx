import type {CheckMode} from "../lib/checkModes";

const choices = [
  ["quick", "Quick check", "Static analysis"],
  ["rules", "Requirement check", "Review rules"],
  ["tests", "Test & verify", "Prepare test cases"],
] as const;

export function CheckPicker({value, change, available, busy, python}: {
  value: CheckMode; change: (next: CheckMode) => void;
  available: boolean; busy: boolean; python: boolean;
}) {
  return <fieldset className="check-picker" disabled={busy}>
    <legend>What do you want to check?</legend>
    <div>{choices.map(([id,title,detail]) =>
      <button key={id} type="button" aria-pressed={id===value}
        disabled={id==="tests"&&!available} onClick={()=>change(id)}>
        <strong>{title}</strong><span>{id==="tests"&&!available?"Unavailable for this file":detail}</span>
      </button>)}</div>
    <p role="status">{value==="quick"
      ? "Read the code without running it. A clean check cannot confirm the program behaves as intended."
      : value==="rules"
        ? "Check code and match text rules without running it. Plain-language requirements are notes for review."
        : "First check the code without running it. Then review inputs and expected outputs. Execution requires separate approval and an available sandbox."}</p>
    <details><summary>Static analysis or testing?</summary>
      <p>{python?"Python AST and Ruff check syntax and code quality.":"Tree-sitter checks syntax and selected code patterns in supported non-Python files."} Static checks can miss logic errors.</p>
      <p>Tests compare actual output with expected output. For example, a discount for orders above 100 should leave an order of exactly 100 unchanged.</p>
    </details>
  </fieldset>;
}
