export type BrowserDownloadEnvironment = {
  document: Pick<Document, "body" | "createElement">;
  url: Pick<typeof URL, "createObjectURL" | "revokeObjectURL">;
  schedule: typeof globalThis.setTimeout;
};

export function isPersistedAnalysisId(value: unknown): value is string {
  return (
    typeof value === "string" &&
    /^an_[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value)
  );
}

const browserEnvironment = (): BrowserDownloadEnvironment => ({
  document: window.document,
  url: window.URL,
  schedule: window.setTimeout.bind(window),
});

export function saveReportBlob(
  blob: Blob,
  filename: string,
  environment: BrowserDownloadEnvironment = browserEnvironment(),
): void {
  const objectUrl = environment.url.createObjectURL(blob);
  let anchor: HTMLAnchorElement | null = null;
  try {
    anchor = environment.document.createElement("a");
    anchor.href = objectUrl;
    anchor.download = filename;
    anchor.hidden = true;
    environment.document.body.appendChild(anchor);
    anchor.click();
    environment.schedule(() => environment.url.revokeObjectURL(objectUrl), 1000);
  } catch {
    environment.url.revokeObjectURL(objectUrl);
    throw new Error("The report could not be downloaded.");
  } finally {
    anchor?.remove();
  }
}
