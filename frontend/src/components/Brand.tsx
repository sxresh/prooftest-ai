import { ShieldCheck } from "lucide-react";
import { Link } from "react-router";

export function Brand({ compact = false }: { compact?: boolean }) {
  return (
    <Link className={`brand${compact ? " brand-compact" : ""}`} to="/">
      <span className="brand-mark" aria-hidden="true"><ShieldCheck size={20} strokeWidth={2.2} /></span>
      <span className="brand-name">proof<span>test</span><i>ai</i></span>
    </Link>
  );
}
