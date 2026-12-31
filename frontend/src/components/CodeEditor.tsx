import { useEffect, useRef } from "react";
import { editor } from "monaco-editor/editor/editor.api.js";
import Worker from "monaco-editor/editor/editor.worker.js?worker";
import "monaco-editor/languages/definitions/python/register.js";
import "monaco-editor/languages/definitions/java/register.js";
import "monaco-editor/languages/definitions/cpp/register.js";
import "monaco-editor/languages/definitions/javascript/register.js";
import "monaco-editor/languages/definitions/typescript/register.js";
import "monaco-editor/languages/definitions/go/register.js";

Object.assign(globalThis, {
  MonacoEnvironment: { getWorker: () => new Worker() },
});
export default function CodeEditor({
  value,
  lang,
  locked,
  change,
}: {
  value: string;
  lang: string;
  locked: boolean;
  change: (text: string) => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const instance = useRef<editor.IStandaloneCodeEditor | null>(null);
  const applying = useRef(false);
  const latest = useRef(change);
  useEffect(() => {
    latest.current = change;
  }, [change]);
  useEffect(() => {
    const theme = () =>
      document.documentElement.dataset.theme === "dark" ? "vs-dark" : "vs";
    const ed = editor.create(host.current!, {
      automaticLayout: true,
      theme: theme(),
      minimap: { enabled: false },
      fontSize: 14,
      lineHeight: 23,
      padding: { top: 14 },
      scrollBeyondLastLine: false,
      links: false,
      wordWrap: "on",
      editContext: false,
      tabSize: 4,
      quickSuggestions: false,
      stickyScroll: { enabled: false },
    });
    instance.current = ed;
    ed.onDidChangeModelContent(() => {
      if (!applying.current) latest.current(ed.getValue());
    });
    const observer = new MutationObserver(() => editor.setTheme(theme()));
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    });
    return () => {
      observer.disconnect();
      ed.dispose();
      instance.current = null;
    };
  }, []);
  useEffect(() => {
    const ed = instance.current!;
    const model = ed.getModel()!;
    const id = lang === "C++" ? "cpp" : lang.toLowerCase() || "plaintext";
    if (model.getLanguageId() !== id) editor.setModelLanguage(model, id);
    ed.updateOptions({
      readOnly: locked,
      ariaLabel: (lang || "Source") + " source code",
    });
  }, [lang, locked]);
  useEffect(() => {
    const ed = instance.current!;
    if (ed.getValue() !== value) {
      applying.current = true;
      try {
        ed.setValue(value);
      } finally {
        applying.current = false;
      }
    }
  }, [value]);
  return <div className="studio-code" ref={host} />;
}

export function Comparison({
  source,
  draft,
  lang,
}: {
  source: string;
  draft: string;
  lang: string;
}) {
  const host = useRef<HTMLDivElement>(null);
  useEffect(() => {
    let cleanup = () => {};
    const frame = requestAnimationFrame(() => {
      const id = lang === "C++" ? "cpp" : lang.toLowerCase() || "plaintext";
      const theme = () =>
        document.documentElement.dataset.theme === "dark" ? "vs-dark" : "vs";
      const diff = editor.createDiffEditor(host.current!, {
        theme: theme(),
        automaticLayout: true,
        readOnly: true,
        originalEditable: false,
        renderSideBySide: true,
        useInlineViewWhenSpaceIsLimited: true,
        renderSideBySideInlineBreakpoint: 700,
        ignoreTrimWhitespace: false,
        maxComputationTime: 2500,
        links: false,
        minimap: { enabled: false },
        originalAriaLabel: "Original source",
        modifiedAriaLabel: "Suggested code",
        scrollBeyondLastLine: false,
        wordWrap: "on",
      });
      const original = editor.createModel(source, id);
      const modified = editor.createModel(draft, id);
      diff.setModel({ original, modified });
      const observer = new MutationObserver(() => editor.setTheme(theme()));
      observer.observe(document.documentElement, {
        attributes: true,
        attributeFilter: ["data-theme"],
      });
      cleanup = () => {
        observer.disconnect();
        diff.setModel(null);
        diff.dispose();
        original.dispose();
        modified.dispose();
      };
    });
    return () => {
      cancelAnimationFrame(frame);
      cleanup();
    };
  }, [source, draft, lang]);
  return (
    <section aria-label="Source comparison">
      <p>Original (removed) → Changes (added) · Inline on narrow screens</p>
      <div className="studio-code" ref={host} />
    </section>
  );
}
