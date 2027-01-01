import { ArrowUpRight, Menu, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, NavLink } from "react-router";
import { Brand } from "./Brand";
import { ThemeToggle } from "./ThemeToggle";

export function SiteNav() {
  const [open, setOpen] = useState(false);
  const menuButtonRef = useRef<HTMLButtonElement>(null);
  const close = () => setOpen(false);

  useEffect(() => {
    if (!open) return;
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      setOpen(false);
      menuButtonRef.current?.focus();
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [open]);

  return (
    <header className="site-header">
      <div className="site-nav wrap">
        <Brand />
        <button aria-controls="site-navigation" aria-expanded={open} aria-label={open ? "Close navigation" : "Open navigation"} className="mobile-menu" onClick={() => setOpen(!open)} ref={menuButtonRef}>
          {open ? <X size={21} /> : <Menu size={21} />}
        </button>
        <nav aria-label="Main navigation" className={`site-links${open ? " site-links-open" : ""}`} id="site-navigation">
          <NavLink onClick={close} to="/#how-it-works" reloadDocument>How it works</NavLink>
          <a onClick={close} href="/#faq">FAQ</a>
          <a onClick={close} href="/#technology">Technology</a>
          <a onClick={close} href="/#transparency">Trust & transparency</a>
          <Link to="/app" onClick={close}>Workspace</Link><ThemeToggle />
          <a className="button button-small button-orange nav-cta" href="/app/new-analysis">Start analyzing <ArrowUpRight size={15} /></a>
        </nav>
      </div>
    </header>
  );
}

export function SiteFooter() {
  return (
    <footer className="site-footer">
      <div className="wrap footer-inner">
        <div><Brand /><p>Static checks across seven languages.</p></div>
        <div className="footer-links"><Link to="/#how-it-works" reloadDocument>How it works</Link><Link to="/login">Sign in</Link><a href="/#transparency">Security & transparency</a><a href="/privacy">Privacy</a><a href="/terms">Terms</a></div>
        <span className="footer-copy">© {new Date().getFullYear()} ProofTest · Static analysis, thoughtfully explained.</span>
      </div>
    </footer>
  );
}
