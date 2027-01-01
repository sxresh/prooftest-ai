import {useState} from "react";

const topics = {
  "Getting started": [
    ["I already use ChatGPT. Why use ProofTest?", "Use both. Bring a suggested fix to ProofTest to review the code, your rules and test evidence together.", "A discount fix can work for prices above 100 but still apply the discount at exactly 100."],
    ["Can I try it without signing in?", "Open How it works to explore a prewritten example without sending your files.", "Follow a warning from the highlighted line to a suggested change."],
    ["Do I need to write test code?", "For supported programs, enter input and expected output. Review the cases before approving execution.", "100 => 100 means that an input of 100 should return 100."],
  ],
  "Testing tools": [
    ["Why is the sandbox unavailable?", "The test service could not return a usable result. Keep your draft open and retry once later. Static checks still work separately.", "If a price should be 90 and no output returns, the result is unverified. It does not count as a failed price calculation."],
    ["Which tools read my code?", "Python AST and Ruff inspect Python. Tree-sitter checks syntax and selected patterns in Java, C++, C, JavaScript, TypeScript and Go. These checks do not run your program.", "Ruff can flag an undefined name. It cannot decide which customers deserve a discount."],
    ["How are tests different?", "When available, sandbox tests run approved inputs and compare the output with your expectation. Modal processes code and inputs when configured.", "If the expected output is 100 and the program prints 90, that case fails."],
    ["How is ProofTest itself tested?", "The project uses pytest for backend tests and Playwright for browser flows. These tests cover ProofTest itself.", "A browser test can check whether History opens a saved report."],
  ],
  "Results & fixes": [
    ["Does a clean report prove my code works?", "It covers only completed checks. Review skipped checks and untested cases separately.", "A date parser may handle ordinary dates but fail on February 29."],
    ["What is a regression?", "A previously passing case fails after a change. Check the same inputs before and after each repair.", "A new withdrawal limit also blocks a valid withdrawal of the full balance."],
    ["What if testing stops early?", "An incomplete test cannot verify the expected output.", "If two cases pass and one times out, one case still needs attention."],
  ],
  "Privacy & control": [
    ["Where does my code go?", "The server receives the selected file for static checks. Sandbox execution and cloud assistance have separate controls. Remove secrets before submitting.", "Replace real account numbers with invented values."],
    ["What can a report reveal?", "Reports can contain filenames and diagnostic details. Review them before sharing.", "A warning may include a private function name."],
    ["Will a suggestion change my local file?", "Review the draft before downloading. Keep your original file separately.", "Save the edited version under a different filename to compare both copies."],
  ],
};
type Topic = keyof typeof topics;

export function Questions(){
  const [expanded,setExpanded]=useState<string | null>(null);
  const [topic,setTopic]=useState<Topic>("Getting started");
  return <section id="faq" className="public-wrap check-explainer" aria-labelledby="faq-heading">
    <h2 id="faq-heading">Questions about ProofTest</h2>
    <div className="topics">{(Object.keys(topics) as Topic[]).map(key=>
      <button key={key} type="button" aria-pressed={key===topic} onClick={()=>{setTopic(key);setExpanded(null)}}>{key}</button>)}</div>
    {topics[topic].map(([question,answer,example],index)=>
      <details key={question} open={expanded===null ? index===0 : expanded===question}><summary onClick={e=>{e.preventDefault();setExpanded(e.currentTarget.parentElement?.hasAttribute("open") ? "" : question)}}>{question}</summary>
        <p>{answer}</p><p className="check-example"><b>Example</b>{example}</p>
      </details>)}
  </section>;
}
