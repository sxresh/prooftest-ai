import { useEffect, useState, type FormEvent } from "react";
import { deviceProfile } from "../lib/api";

export function DeviceProfile() {
  const [google, setGoogle] = useState<{name?:string,email?:string}>({});
  const [key, setKey] = useState("");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [message, setMessage] = useState("Loading personal details…");

  useEffect(() => {
    let active = true;
    void deviceProfile().then(({key:id,google}) => {
      if (!active) return;
      setGoogle(google);
      const storageKey = "pt.profile." + id;
      const raw = localStorage.getItem(storageKey);
      setKey(storageKey);
      setMessage("");
      if (!raw) return;
      try {
        const value = JSON.parse(raw);
        if (typeof value.name !== "string" || typeof value.email !== "string") throw Error();
        setName(value.name.slice(0,100));
        setEmail(value.email.slice(0,254));
      } catch {
        setMessage("Saved details could not be read. Save again or clear them.");
      }
    }).catch(() => {
      if (active) setMessage("Couldn't load device details. Check your session and browser storage.");
    });
    return () => { active = false; };
  }, []);

  function save(event: FormEvent) {
    event.preventDefault();
    if (!key || !name.trim()) return setMessage("Enter a name.");
    try {
      localStorage.setItem(key, JSON.stringify({name:name.trim(), email:email.trim()}));
      setName(name.trim());
      setMessage("Details saved on this device.");
    } catch {
      setMessage("Could not save details. Check browser storage.");
    }
  }

  function clear() {
    try {
      localStorage.removeItem(key);
      setName("");
      setEmail("");
      setMessage("Details removed from this device.");
    } catch {
      setMessage("Could not clear details. Check browser storage.");
    }
  }

  return <section className="pt-review">
    <h2>Google account</h2>
    {google.name || google.email ? <div className="pt-identity">
      <span aria-hidden="true">{Array.from(google.name || google.email || "G")[0]}</span>
      <div><strong>{google.name || "Google account"}</strong>
      {google.email && <p>{google.email} · Verified email</p>}</div></div>
      : key && <p>Sign out and sign in again to share your Google name and verified email for this session.</p>}
    <h3>Personal details on this device</h3>
    <p>These details stay in this browser after sign-out. Anyone with access to browser storage can read them. They don’t change your Google login or appear in reports.</p>
    <form onSubmit={save} autoComplete="off">
      {(google.name || google.email) && <button className="pt-select" type="button" onClick={()=>{
        setName(google.name || name); setEmail(google.email || email); setMessage("Review your details before saving.");
      }}>Use Google details</button>}
      <div className="pt-profile">
        <label>Full name<input required maxLength={100} disabled={!key} value={name}
          onChange={e=>{setName(e.target.value); setMessage("");}} /></label>
        <label>Contact email<input type="email" required maxLength={254} disabled={!key} value={email}
          onChange={e=>{setEmail(e.target.value); setMessage("");}} /></label>
      </div>
      <div className="pt-tools">
        <button className="pt-primary" disabled={!key}>Save details</button>
        <button type="button" disabled={!key} onClick={clear}>Clear details</button>
      </div>
      <p role="status">{message}</p>
    </form>
  </section>;
}
