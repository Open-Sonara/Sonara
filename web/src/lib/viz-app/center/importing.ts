/**
 * Sonara Visualizer (Phase 44), U2: an import from start to end, without the dialog. A file or pasted text is read on this
 * device (`formats.ts`, or a module's importer when Sonara's own readers don't know it), the server says what it is before
 * anything is kept (`/presets/check`, `/packages/check`), and only then is it saved, with a still picture made here.
 * Errors come back as sentences for people.
 * Not desktop-synced; no `next/*` imports.
 */
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { PresetDocument } from "../document";
import { importersFor, MAX_IMPORT_BYTES, type VizImporter, vizModulesApi } from "../modules";
import { presetHref, VIZ_HOME } from "../nav";
import { centerApi } from "./api";
import { formatLabel, type ImportReading, MAX_FILE_BYTES, nameFromFile, readImport } from "./formats";
import type { PackageCheck, PresetCheck } from "./types";

export interface ImportSource {
  text: string;
  fileName: string | null;
}

export interface ImportItem {
  key: string;
  fileName: string | null;
  phase: "reading" | "ready" | "error" | "saving" | "saved" | "failed";
  error: string | null;
  reading: ImportReading | null;
  /** The module that read it, when Sonara's own readers didn't. */
  readBy: string | null;
  check: PresetCheck | null;
  pkg: PackageCheck | null;
  /** The person's own words for it. */
  name: string;
  author: string;
  license: string;
  /** Make a still picture on this device when it's saved. */
  still: boolean;
  saved: { href: string; label: string } | null;
}

let counter = 0;

export function newItem(fileName: string | null): ImportItem {
  counter += 1;
  return { key: `import-${counter}`, fileName, phase: "reading", error: null, reading: null, readBy: null, check: null, pkg: null, name: "", author: "", license: "", still: false, saved: null };
}

/** A file's text, or why it can't be read. */
export async function fileText(file: File): Promise<{ text: string } | { error: string }> {
  if (file.size === 0) return { error: "The file is empty." };
  if (file.size > MAX_FILE_BYTES) return { error: "It’s larger than 3 MB, more than a preset file can be." };
  try {
    return { text: await file.text() };
  } catch {
    return { error: "The file couldn’t be opened. It may have moved, or this browser may not be allowed to read it." };
  }
}

/** What a reader or the server said, as a sentence. */
function said(error: unknown, fallback: string): string {
  if (isApiError(error) && error.status === 413) return "It’s larger than the server takes for a preset.";
  if (isApiError(error) && error.status === 403) return "You can’t add presets here. Ask the person who runs this server.";
  return errorMessage(error, fallback);
}

/** Reads one file or text: Sonara's own readers first, then a module's importer that reads files of its ending. */
export async function readSource(item: ImportItem, source: ImportSource, importers: readonly VizImporter[]): Promise<ImportItem> {
  const own = await readImport(source.text, source.fileName);
  let reading: ImportReading | null = "reading" in own ? own.reading : null;
  let readBy: string | null = null;
  let error = "error" in own ? own.error : null;
  if (!reading && source.fileName) {
    const importer = importersFor(source.fileName, importers).find((i) => i.healthy) ?? importersFor(source.fileName, importers)[0];
    if (importer && new TextEncoder().encode(source.text).length <= MAX_IMPORT_BYTES) {
      try {
        const made = await vizModulesApi.read(importer, { name: source.fileName, text: source.text });
        reading = {
          kind: "preset",
          format: `module:${importer.module_id}`,
          document: made.document,
          file: null,
          sourceText: null,
          sourceFormat: null,
          problems: [],
          notes: [...made.said, ...made.notes.map((n) => n.message)],
          missing: [],
          compatibility: made.said.length ? "partly" : "full",
          name: made.name || nameFromFile(source.fileName),
          author: typeof made.document.meta?.author === "string" ? made.document.meta.author : "",
          license: typeof made.document.meta?.license === "string" ? made.document.meta.license : "",
        };
        readBy = importer.module_name;
        error = null;
      } catch (failure) {
        error = said(failure, `${importer.module_name} couldn’t read it.`);
      }
    }
  }
  if (!reading) return { ...item, phase: "error", error: error ?? "Sonara can’t read this." };
  const base: ImportItem = { ...item, reading, readBy, name: reading.name || nameFromFile(source.fileName) || "Imported preset", author: reading.author, license: reading.license };
  try {
    if (reading.kind === "preset" && reading.document) {
      const check = await centerApi.check(reading.document);
      // Shader code from a file runs only when the person asks: then no still picture without asking either.
      return { ...base, phase: "ready", check, still: !check.requirements.code };
    }
    if (reading.kind === "package" && reading.file) {
      const pkg = await centerApi.checkPackage(reading.file);
      return { ...base, phase: "ready", pkg, name: pkg.name || base.name, author: pkg.author, license: pkg.license };
    }
    return { ...base, phase: "ready" };
  } catch (failure) {
    return { ...base, phase: "error", error: said(failure, "The server couldn’t check it.") };
  }
}

/** Where it came from, in words: "MilkDrop preset", "read by <module>". */
export function sourceWords(item: Pick<ImportItem, "reading" | "readBy">): string {
  if (!item.reading) return "";
  if (item.readBy) return `Read by ${item.readBy}`;
  return formatLabel(item.reading.format);
}

/** How well it came over, for presets of other programs. */
export function compatibilityWords(reading: ImportReading): { label: string; tone: "good" | "warning" | "bad" } | null {
  if (reading.kind !== "preset" || reading.format === "sonara") return null;
  if (reading.compatibility === "full") return { label: "Looks as it did there", tone: "good" };
  if (reading.compatibility === "partly") return { label: "Partly as it was", tone: "warning" };
  return { label: "Not much is left of it", tone: "bad" };
}

/** Everything to know before saving, as sentences: what's missing, what changed, problems by line. */
export function importNotes(item: Pick<ImportItem, "reading" | "check" | "pkg">): string[] {
  const reading = item.reading;
  if (!reading) return [];
  const notes = [
    ...reading.missing.map((m) => `${m.part}: ${m.reason}`),
    ...reading.problems.slice(0, 5).map((p) => (p.line > 0 ? `Line ${p.line}: ${p.message}` : p.message)),
    ...(reading.problems.length > 5 ? [`And ${reading.problems.length - 5} more problems.`] : []),
    ...reading.notes,
    ...(item.check?.notes ?? []).map((n) => n.message),
    ...(item.pkg?.facts?.notes ?? []).map((n) => n.message),
  ];
  return [...new Set(notes.filter(Boolean))];
}

/** The document with the person's name, author and license. */
function credited(doc: PresetDocument, item: ImportItem): PresetDocument {
  return { ...doc, meta: { ...doc.meta, name: item.name.trim().slice(0, 100) || doc.meta.name, author: item.author.trim().slice(0, 100), license: item.license.trim().slice(0, 60) } };
}

/**
 * Saves one checked item. `makeStill` draws the picture on this device (null when it can't); a picture that can't be made
 * or kept doesn't stop the import.
 */
export async function saveItem(item: ImportItem, makeStill: (doc: PresetDocument) => Promise<Blob | null>): Promise<ImportItem> {
  const reading = item.reading;
  if (!reading) return item;
  try {
    if (reading.kind === "preset" && reading.document) {
      const doc = credited(reading.document, item);
      const saved = await centerApi.importPreset({
        document: doc,
        name: doc.meta.name,
        ...(reading.sourceFormat && reading.sourceText ? { source_format: reading.sourceFormat, source_text: reading.sourceText } : {}),
      });
      if (item.still) {
        try {
          const picture = await makeStill(doc);
          if (picture) {
            const image = await centerApi.uploadImage(picture, "preview", "preview.png");
            await centerApi.setPreview(saved.preset, image.id);
          }
        } catch {
          // The preset is saved; it shows a plain tile until it has a picture.
        }
      }
      return { ...item, phase: "saved", saved: { href: presetHref(saved.preset.ref), label: "Show it" } };
    }
    if (reading.kind === "collection" && reading.file) {
      const saved = await centerApi.importCollection(reading.file, item.name.trim() || undefined);
      return { ...item, phase: "saved", saved: { href: `/visualizer/collections/${saved.collection.id}`, label: "Open the collection" } };
    }
    if (reading.kind === "package" && reading.file) {
      const saved = await centerApi.installPackage(reading.file, item.name.trim() || undefined);
      const href = saved.preset_ref ? presetHref(saved.preset_ref) : saved.collection_id ? `/visualizer/collections/${saved.collection_id}` : VIZ_HOME;
      return { ...item, phase: "saved", saved: { href, label: saved.collection_id ? "Open the collection" : "Show it" } };
    }
    return { ...item, phase: "failed", error: "There is nothing to save." };
  } catch (failure) {
    return { ...item, phase: "failed", error: said(failure, "Couldn’t save it.") };
  }
}
