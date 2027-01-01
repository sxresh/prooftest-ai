import {Questions} from "../components/Questions";
import {useEffect} from "react";
import {Workflow} from "../components/Workflow";
import { Braces, ArrowRight, ArrowUpRight, LockKeyhole, ShieldCheck } from "lucide-react";
import { useLocation, useSearchParams } from "react-router";
import { SiteFooter, SiteNav } from "../components/SiteNav";

export function LandingPage() {
  const location=useLocation();
  useEffect(()=>{
    const id=window.location.hash.slice(1) || (window.location.pathname==="/how-it-works"?"how-it-works":"");
    if(id) document.getElementById(id)?.scrollIntoView();
  },[location]);
  const [params] = useSearchParams();
  const authFailed = params.get("auth") === "failed";

  return (
    <div className="marketing-page public-product-page">
      <SiteNav />
      {authFailed && <div className="auth-alert" role="status">Google sign-in wasn’t completed. You can try again whenever you’re ready. <a href="/login">Return to sign in</a></div>}
      <main>
        <section className="public-hero">
          <div className="public-wrap studio-hero"><div className="public-hero-content">
            <p className="eyebrow">STATIC ANALYSIS · 7 LANGUAGES</p>
            <h1>Does your code do <span>what you intended?</span></h1>
            <p>From requirements to results, with evidence at every step. Check code, review changes and compare test outputs.</p>
            <div className="public-actions">
              <a className="button button-orange" href="/app/new-analysis">Start analyzing <ArrowUpRight aria-hidden="true" size={16} /></a>
              <a className="studio-toggle" href="#how-it-works">Try a sample</a>
              <a className="public-text-link" href="/#how-it-works">How analysis works <ArrowRight aria-hidden="true" size={15} /></a>
            </div>
            <ul className="public-boundaries" aria-label="Analysis boundaries">
              <li><Braces aria-hidden="true" size={16} /> Static analysis by default</li>
              <li><LockKeyhole aria-hidden="true" size={16} /> Static checks do not run code</li>
              <li><ShieldCheck aria-hidden="true" size={16} /> Reports may include identifiers</li>
            </ul>
          </div>
          <aside className="studio-preview" aria-label="Example Python review">
            <header>withdraw.py <span>Python</span></header>
            <pre>{"1   def withdraw(balance, amount):\n"}<mark>2       return balance - amount</mark></pre>
            <article><strong>Line 2 · Missing amount check</strong><p>Subtracting a negative amount increases the balance.</p><code>1,000 − (−100) = 1,100</code></article>
          </aside></div>
        </section>

        <Workflow/>
        <section id="technology" className="pt-section public-wrap">
          <p className="eyebrow">TECHNOLOGY</p><h2>What each check covers</h2>
          <div className="pt-grid">
            <article><strong>Python AST and Ruff</strong><p>Review syntax, missing function documentation, unused imports and undefined names in Python.</p><code>.py</code></article>
            <article><strong>Tree-sitter</strong><p>Find syntax problems and selected structural issues in Java, C++, C, JavaScript, TypeScript and Go. These checks do not compile or type-check your program.</p><code>.java .cpp .c .js .ts .go</code></article>
            <article><strong>Optional AI assistance</strong><p>Read rule explanations without AI. Choose on-device AI where supported, or explicitly share a non-sensitive sample with Gemini when cloud review is enabled.</p><code>Optional · Review before use</code></article>
          </div>
        </section>
        <section id="transparency" className="pt-section public-wrap">
          <p className="eyebrow">TRUST &amp; TRANSPARENCY</p><h2>Your source and your results</h2>
          <div className="pt-grid">
            <article><strong>Source handling</strong><p>The server receives the selected file for static checks. Only a separate, explicit sandbox test runs the current draft. Remove credentials and private data before submitting.</p></article>
            <article><strong>Saved reports</strong><p>History keeps findings and filenames for 30 days. Diagnostics may mention identifiers. Download your edited code separately before leaving.</p></article>
            <article><strong>Limits of a clean result</strong><p>No findings means the enabled checks found no issues. Review changes and test your program before relying on it.</p></article>
          </div>
        </section>
        <Questions/>
        <section className="public-cta">
          <div className="public-wrap public-cta-inner"><div><p className="eyebrow">PROOFTEST</p><h2>Start with the code you want to understand.</h2></div><a className="button button-orange" href="/app">Open the workspace <ArrowUpRight aria-hidden="true" size={16} /></a></div>
        </section>
      </main>
      <SiteFooter />
    </div>
  );
}
