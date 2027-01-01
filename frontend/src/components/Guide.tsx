export function Guide() {
  return <nav className="pt-guide" aria-label="Learn ProofTest">
    <a href="/#how-it-works">How it works</a>
    <a href="/#faq">Questions & examples</a>
  </nav>;
}

export function Steps({ current }: {current:number}) {
  return <ol className="pt-steps" aria-label="Review stages">
    {["Code","Issues","Fixes","Results"].map((name,i) =>
      <li key={name} aria-current={i===current ? "step" : undefined}>
        <span>{i+1}</span>{name}
      </li>)}
  </ol>;
}
