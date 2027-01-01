import { useEffect, useState } from "react";
import { ArrowLeft, ArrowUpRight, Braces, LockKeyhole, ShieldCheck } from "lucide-react";
import { Link, useLocation, useSearchParams } from "react-router";
import { githubAvailable, githubLoginUrl, loginUrl } from "../lib/api";
import { Brand } from "../components/Brand";
import { ThemeToggle } from "../components/ThemeToggle";

export function LoginPage() {
  const [github, setGithub] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    githubAvailable(controller.signal).then(setGithub).catch(() => {});
    return () => controller.abort();
  }, []);
  const [params] = useSearchParams();
  const expired = useLocation().state?.reason === "session";
  const loggedOut = params.get("logged_out") === "1";

  return (
    <main className="login-page public-login-page">
      <header className="public-login-header"><Brand /><ThemeToggle /><Link to="/" className="back-link"><ArrowLeft aria-hidden="true" size={15} /> Back to home</Link></header>
      <div className="public-login-content">
        <section className="public-login-intro" aria-labelledby="login-intro-title">
          <p className="eyebrow">CODE REVIEW · 7 LANGUAGES</p>
          <h1 id="login-intro-title">Find the issue.<br/><span>Understand the fix.</span></h1>
          <p>Upload a file, explore line-by-line explanations and recheck your edits before downloading the revised code.</p>
          <ul><li><Braces aria-hidden="true" size={16} /> Python, Java, C, C++, JavaScript, TypeScript and Go</li><li><LockKeyhole aria-hidden="true" size={16} /> Static checks do not run code</li><li><ShieldCheck size={16}/> Optional on-device AI in supported browsers</li></ul><Link className="pt-tour" to="/#how-it-works">Continue as guest →</Link>
        </section>
        <section aria-labelledby="login-title" className="public-login-card">
          <span className="pt-login-icon"><ShieldCheck size={27}/></span>
          <h2 id="login-title">Sign in to ProofTest</h2>
          <p>{github ? "Choose the account you used before to see your history." : "Sign in securely with your Google account."}</p>
          {expired && !loggedOut && <p role="status">Your session ended. Sign in again to continue.</p>}
          {loggedOut && <div className="public-login-notice" role="status">You’ve been signed out securely.</div>}
          <a className="button button-orange public-google-button" href={loginUrl()}><GoogleGlyph /> Continue with Google <ArrowUpRight aria-hidden="true" size={16} /></a>
          {github && (
            <a className="button public-google-button" href={githubLoginUrl()}>
              Continue with GitHub <ArrowUpRight aria-hidden="true" size={16} />
            </a>
          )}
          {github && <p>GitHub sign-in creates a separate workspace. No repository access is requested.</p>}
          <p className="public-login-security"><LockKeyhole aria-hidden="true" size={14} /> ProofTest never sees your password.</p>
          <details className="review-options"><summary>What Google shares</summary>
            <p>Your name and verified email can appear in My account. Google keeps your password private.</p>
          </details>
        </section>
      </div>
      <footer className="public-login-footer"><span>ProofTest</span><a href="/privacy">Privacy</a><a href="/terms">Terms</a><span>Static analysis by default</span></footer>
    </main>
  );
}

function GoogleGlyph() {
  return <svg aria-hidden="true" className="google-glyph" viewBox="0 0 24 24"><path fill="currentColor" d="M21.6 12.23c0-.71-.06-1.39-.18-2.05H12v3.88h5.38a4.6 4.6 0 0 1-2 3.02v2.52h3.24c1.9-1.75 2.98-4.33 2.98-7.37Z"/><path fill="currentColor" d="M12 22c2.7 0 4.96-.9 6.62-2.4l-3.24-2.52c-.9.6-2.05.96-3.38.96-2.6 0-4.8-1.75-5.59-4.1H3.06v2.6A10 10 0 0 0 12 22Z"/><path fill="currentColor" d="M6.41 13.94A6.03 6.03 0 0 1 6.1 12c0-.67.11-1.33.31-1.94v-2.6H3.06A10 10 0 0 0 2 12c0 1.63.39 3.17 1.06 4.54l3.35-2.6Z"/><path fill="currentColor" d="M12 5.96c1.47 0 2.8.5 3.84 1.52l2.88-2.88C16.95 2.98 14.7 2 12 2a10 10 0 0 0-8.94 5.46l3.35 2.6C7.2 7.71 9.4 5.96 12 5.96Z"/></svg>;
}
