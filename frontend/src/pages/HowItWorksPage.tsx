import { ArrowRight, ArrowUpRight, Braces, Check, FileCode2, LockKeyhole, Timer } from "lucide-react";
import { Link } from "react-router";
import { loginUrl } from "../lib/api";
import { SiteFooter, SiteNav } from "../components/SiteNav";

export function HowItWorksPage() {
  return <div className="marketing-page method-page"><SiteNav /><main>
    <section className="method-hero"><div className="method-wrap"><p className="eyebrow">ANALYSIS METHOD</p><h1>Understand the code.<br /><span>See the evidence.</span></h1><p>A bounded static analysis flow shows what was inspected, which rule raised a finding, and where to verify it in your source.</p><div className="method-actions"><a className="button button-orange" href={loginUrl()}>Open the workspace <ArrowUpRight aria-hidden="true" size={16} /></a><Link className="method-link" to="/">Back to overview <ArrowRight aria-hidden="true" size={15} /></Link></div></div></section>

    <section className="method-content"><div className="method-wrap method-flow">
      <div><p className="eyebrow">WORKFLOW</p><h2>From selected source to reviewable findings.</h2><p>Analysis is limited to the Python source you submit. The current workspace accepts pasted source for one file per request.</p></div>
      <ol className="method-steps-list">
        <li><span className="method-step-number">01</span><div><h3>Choose a Python file</h3><p>Provide a safe relative filename and source text. The backend validates the request before analysis.</p></div><FileCode2 aria-hidden="true" size={18} /></li>
        <li><span className="method-step-number">02</span><div><h3>Inspect structure and rules</h3><p>Python AST parses the source; Ruff reports configured lint findings. Submitted code is never imported or executed.</p></div><Braces aria-hidden="true" size={18} /></li>
        <li><span className="method-step-number">03</span><div><h3>Review the evidence</h3><p>Findings include severity, rule identifier, message, and source location. Optional AI suggestions remain separate from static findings.</p></div><Check aria-hidden="true" size={18} /></li>
      </ol>
    </div></section>

    <section className="method-limits"><div className="method-wrap method-limits-grid"><div><p className="eyebrow">BOUNDED INPUT</p><h2>Explicit limits keep each request predictable.</h2></div><dl><div><dt>UTF-8 source</dt><dd>256 KiB maximum</dd></div><div><dt>Python source</dt><dd>10,000 lines maximum</dd></div><div><dt>Analysis deadline</dt><dd><Timer aria-hidden="true" size={15} /> Five seconds for AST and Ruff together</dd></div><div><dt>Persistence</dt><dd><LockKeyhole aria-hidden="true" size={15} /> Findings and metadata; raw source is not retained with completed results</dd></div></dl></div></section>

    <section className="method-assurance"><div className="method-wrap"><p>Static analysis can identify patterns and syntax issues, but it does not prove program behavior or replace review in the surrounding application context.</p></div></section>
  </main><SiteFooter /></div>;
}
