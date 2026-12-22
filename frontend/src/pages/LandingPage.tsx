import { ArrowRight, ArrowUpRight, Braces, FileCode2, LockKeyhole, ShieldCheck } from "lucide-react";
import { Link, useSearchParams } from "react-router";
import { loginUrl } from "../lib/api";
import { SiteFooter, SiteNav } from "../components/SiteNav";

export function LandingPage() {
  const [params] = useSearchParams();
  const authFailed = params.get("auth") === "failed";

  return (
    <div className="marketing-page public-product-page">
      <SiteNav />
      {authFailed && <div className="auth-alert" role="status">Google sign-in wasn’t completed. You can try again whenever you’re ready. <Link to="/login">Return to sign in</Link></div>}
      <main>
        <section className="public-hero">
          <div className="public-wrap public-hero-content">
            <p className="eyebrow">PYTHON STATIC ANALYSIS</p>
            <h1>Review Python with <span>evidence.</span></h1>
            <p>Inspect source structure and code quality with Python AST and Ruff. Findings include the rule, severity, and source location so you can verify them in context.</p>
            <div className="public-actions">
              <a className="button button-orange" href={loginUrl()}>Start analyzing <ArrowUpRight aria-hidden="true" size={16} /></a>
              <Link className="public-text-link" to="/how-it-works">How analysis works <ArrowRight aria-hidden="true" size={15} /></Link>
            </div>
            <ul className="public-boundaries" aria-label="Analysis boundaries">
              <li><Braces aria-hidden="true" size={16} /> Static analysis only</li>
              <li><LockKeyhole aria-hidden="true" size={16} /> Submitted code is not executed</li>
              <li><ShieldCheck aria-hidden="true" size={16} /> Source is not retained with results</li>
            </ul>
          </div>
        </section>

        <section className="public-section public-workflow" aria-labelledby="workflow-title">
          <div className="public-wrap public-section-grid">
            <div>
              <p className="eyebrow">CURRENT WORKFLOW</p>
              <h2 id="workflow-title">One selected Python file, from input to findings.</h2>
              <p>Paste source into the analysis workspace, submit it for bounded static checks, then review the returned findings or revisit saved analysis history.</p>
            </div>
            <ol className="public-steps">
              <li><span>01</span><div><strong>Choose the source</strong><p>Submit one Python file that you select.</p></div><FileCode2 aria-hidden="true" size={17} /></li>
              <li><span>02</span><div><strong>Inspect without execution</strong><p>AST and Ruff produce bounded, source-located results.</p></div><Braces aria-hidden="true" size={17} /></li>
              <li><span>03</span><div><strong>Verify each finding</strong><p>Review severity, rule identifiers, messages, and locations.</p></div><ShieldCheck aria-hidden="true" size={17} /></li>
            </ol>
          </div>
        </section>

        <section className="public-section public-method" aria-labelledby="method-title">
          <div className="public-wrap public-method-inner">
            <div><p className="eyebrow">ANALYSIS METHOD</p><h2 id="method-title">Deterministic checks, clear boundaries.</h2></div>
            <p>Python AST parsing and Ruff diagnostics remain separate from optional AI assistance. No opaque quality score is presented. Review the analysis method and its limits before you submit code.</p>
            <Link className="public-text-link" to="/how-it-works">Read the method <ArrowRight aria-hidden="true" size={15} /></Link>
          </div>
        </section>

        <section className="public-cta">
          <div className="public-wrap public-cta-inner"><div><p className="eyebrow">PROOFTEST AI</p><h2>Start with the code you want to understand.</h2></div><a className="button button-orange" href={loginUrl()}>Open the workspace <ArrowUpRight aria-hidden="true" size={16} /></a></div>
        </section>
      </main>
      <SiteFooter />
    </div>
  );
}
