import { BlobReader, ZipReader } from "@zip.js/zip.js";
import {
  MAX_SOURCE_BYTES,
  validateAnalysisInput,
} from "./analysisWorkspace.ts";
import { language } from "./repairs.ts";

export type ProjectFile = { path: string; text: string };
export async function readProject(file: Blob) {
  const limit = 8 * 1024 * 1024;
  if (file.size > limit) throw Error("ZIP exceeds 8 MiB.");
  const archive = new ZipReader(new BlobReader(file), { useWebWorkers: false });
  const seen = new Set<string>();
  const files: ProjectFile[] = [];
  let skipped = 0,
    total = 0;
  try {
    for await (const entry of archive.getEntriesGenerator()) {
      const path = entry.filename;
      const key = path.normalize("NFC").toLowerCase();
      const parts = (entry.directory ? path.replace(/\/$/, "") : path).split(
        "/",
      );
      if (seen.size >= 256) throw Error("ZIP exceeds 256 entries.");
      if (
        entry.encrypted ||
        entry.symlink ||
        seen.has(key) ||
        path.length > 512 ||
        /[\\:\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]/u.test(path) ||
        parts.some((part) => !part || part === "." || part === "..")
      ) {
        throw Error("Unsafe, duplicate or encrypted ZIP entry.");
      }
      seen.add(key);
      if (entry.directory) continue;
      if (
        !language(path) ||
        parts.some(
          (p) =>
            p.startsWith(".") ||
            /^(node_modules|vendor|dist|build|__pycache__)$/i.test(p),
        )
      ) {
        skipped++;
        continue;
      }
      if (
        files.length >= 50 ||
        entry.uncompressedSize > MAX_SOURCE_BYTES ||
        total + entry.uncompressedSize > limit
      )
        throw Error("Limit: 50 source files, 2 MiB each, 8 MiB combined.");
      const decoder = new TextDecoder("utf-8", { fatal: true });
      let text = "",
        bytes = 0;
      await entry.getData(
        new WritableStream<Uint8Array>({
          write(chunk) {
            bytes += chunk.byteLength;
            total += chunk.byteLength;
            if (bytes > entry.uncompressedSize || total > limit)
              throw Error("ZIP size mismatch.");
            text += decoder.decode(chunk, { stream: true });
          },
        }),
        { checkSignature: true, checkOverlappingEntry: true },
      );
      text += decoder.decode();
      if (bytes !== entry.uncompressedSize || text.includes("\0"))
        throw Error("Invalid source data.");
      if (!text.trim()) {
        skipped++;
        continue;
      }
      const check = validateAnalysisInput(path, text);
      if (check.filenameError || check.sourceError)
        throw Error(
          check.filenameError || check.sourceError || "Invalid source",
        );
      files.push({ path, text });
    }
    if (!files.length)
      throw Error("No supported non-empty source files found.");
    return { files, skipped };
  } finally {
    await archive.close();
  }
}
