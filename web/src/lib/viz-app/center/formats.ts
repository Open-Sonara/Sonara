/**
 * Sonara Visualizer (Phase 44), U2: reading a file or pasted text for an import. Sonara's own files (a preset, a
 * collection, a package of the registry) are recognised here; other programs' presets (MilkDrop, Butterchurn, Shadertoy,
 * ISF …) by the engine's readers in `lib/visualizer/formats/`, which are found by themselves (`import.meta.glob`) and loaded
 * only when somebody imports. A reader there is a module with a function `import<Name>(text, credits)` that answers
 * `{ preset, problems, notes, compatibility, missing?, changes }`; its file's name is the format's id.
 * Nothing here runs what a file holds, fetches an address it names, or keeps anything: saving is the dialog's.
 * Not desktop-synced; no `next/*` imports.
 */
import type { PresetDocument } from "../document";
import type { SourceFormat } from "./types";

/** What an engine reader answers (V3's shaders, V6's MilkDrop family). */
export interface ForeignImport {
  preset: PresetDocument | null;
  problems: { line: number; message: string }[];
  notes: string[];
  compatibility: "full" | "partly" | "none";
  missing?: { part: string; reason: string }[];
  changes?: { path: string; message: string }[];
}

type Reader = (text: string, credits?: Record<string, unknown>) => ForeignImport;
type ReaderModule = Record<string, unknown>;

/** The engine's readers by format id, each loaded only when it's asked. Missing in builds without them: then none. */
const READERS: Record<string, () => Promise<ReaderModule>> = Object.fromEntries(
  Object.entries(import.meta.glob<ReaderModule>(["../../visualizer/formats/*.ts", "!../../visualizer/formats/*.test.ts"])).map(([path, load]) => [
    path.replace(/^.*\//, "").replace(/\.ts$/, ""),
    load,
  ]),
);

/** The formats the server keeps the original text of (`source_format`). */
export const SOURCE_FORMATS: readonly SourceFormat[] = ["milkdrop", "butterchurn", "shadertoy", "isf"];

const LABELS: Record<string, string> = {
  sonara: "Sonara preset",
  collection: "Sonara collection",
  package: "Package from the registry",
  milkdrop: "MilkDrop preset",
  butterchurn: "Butterchurn preset",
  shadertoy: "Shadertoy shader",
  isf: "ISF shader",
};

export function formatLabel(id: string): string {
  return LABELS[id] ?? `${id.charAt(0).toUpperCase()}${id.slice(1)} file`;
}

/** Which readers fit a file's ending best (they're tried first). */
const ENDINGS: Record<string, string[]> = {
  ".milk": ["milkdrop"],
  ".prjm": ["milkdrop"],
  ".fs": ["isf"],
  ".frag": ["shadertoy", "isf"],
  ".glsl": ["shadertoy", "isf"],
  ".json": ["butterchurn"],
};

let readable: Promise<string[]> | null = null;

/** The formats this build reads besides Sonara's own: the engine's modules that have a reader (loaded once, on the first import). */
export function foreignFormats(): Promise<string[]> {
  readable ??= Promise.all(Object.keys(READERS).map(async (id) => ((await reader(id)) ? id : null))).then((ids) => ids.filter((id): id is string => id !== null));
  return readable;
}

/** File endings to offer in the file picker for these formats. */
export function acceptedEndings(formats: readonly string[]): string[] {
  const endings = Object.entries(ENDINGS).filter(([, ids]) => ids.some((id) => formats.includes(id))).map(([ending]) => ending);
  return [...new Set([".json", ...endings, ".txt"])];
}

/** A file is at most this big (the server's import limit, pictures inside included). */
export const MAX_FILE_BYTES = 3 * 1024 * 1024;
/** The original text of another program's preset is kept up to this size. */
export const MAX_SOURCE_BYTES = 512 * 1024;

export type ImportKind = "preset" | "collection" | "package";

export interface ImportReading {
  kind: ImportKind;
  /** `sonara`, `collection`, `package`, or the id of another program's format. */
  format: string;
  /** A preset's document (normalized), or null for a collection or package. */
  document: PresetDocument | null;
  /** The file of a collection or package, as it came. */
  file: Record<string, unknown> | null;
  /** The other program's text, to keep (null for Sonara's files, or when it's too long to keep). */
  sourceText: string | null;
  sourceFormat: SourceFormat | null;
  problems: { line: number; message: string }[];
  /** What differs from what its author saw, what to know about the license. */
  notes: string[];
  missing: { part: string; reason: string }[];
  compatibility: "full" | "partly" | "none";
  name: string;
  author: string;
  license: string;
}

export type ReadResult = { reading: ImportReading } | { error: string };

const record = (value: unknown): Record<string, unknown> | null => (value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : null);
const text = (value: unknown, max = 200) => (typeof value === "string" ? value.trim().slice(0, max) : "");
const bytes = (value: string) => new TextEncoder().encode(value).length;

/** The name a file gives itself: "Author - Title.milk" → "Title", else the name without its ending. */
export function nameFromFile(fileName: string | null): string {
  if (!fileName) return "";
  const bare = fileName.replace(/\.[^.]+$/, "").trim();
  const parts = bare.split(" - ");
  return (parts.length > 1 ? parts.slice(1).join(" - ") : bare).slice(0, 100);
}

async function sonaraPreset(raw: Record<string, unknown>): Promise<ReadResult> {
  const { normalize } = await import("@/lib/visualizer/scene/normalize");
  const result = normalize(raw);
  if ("error" in result && result.error) return { error: result.error.message };
  const doc = (result as { doc: PresetDocument }).doc;
  const notes = ((result as { notes?: { message: string }[] }).notes ?? []).map((n) => n.message);
  const meta = record(doc.meta) ?? {};
  return {
    reading: {
      kind: "preset",
      format: "sonara",
      document: doc,
      file: null,
      sourceText: null,
      sourceFormat: null,
      problems: [],
      notes,
      missing: [],
      compatibility: "full",
      name: text(meta.name, 100),
      author: text(meta.author, 100),
      license: text(meta.license, 60),
    },
  };
}

function sonaraFile(kind: "collection" | "package", raw: Record<string, unknown>): ReadResult {
  const content = record(raw.content);
  const meta = record(content?.meta);
  return {
    reading: {
      kind,
      format: kind,
      document: null,
      file: raw,
      sourceText: null,
      sourceFormat: null,
      problems: [],
      notes: [],
      missing: [],
      compatibility: "full",
      name: text(raw.name, 100) || text(meta?.name, 100),
      author: text(raw.author, 100),
      license: text(raw.license, 60),
    },
  };
}

async function reader(id: string): Promise<Reader | null> {
  const load = READERS[id];
  if (!load) return null;
  try {
    const loaded = await load();
    const found = Object.entries(loaded).find(([name, value]) => /^import[A-Z]/.test(name) && typeof value === "function");
    return found ? (found[1] as Reader) : null;
  } catch {
    return null;
  }
}

/** Another program's text through the engine's readers: those that fit the ending first, the first that makes a preset wins. */
async function foreign(source: string, fileName: string | null, json: boolean, damaged = false): Promise<ReadResult> {
  const ending = fileName ? (/\.[^.]+$/.exec(fileName.toLowerCase())?.[0] ?? "") : "";
  const all = await foreignFormats();
  // The ending says most; without one, JSON goes to the readers of JSON files first, other text to the rest first.
  const likely = ENDINGS[ending] ?? (json ? ENDINGS[".json"] : all.filter((id) => !ENDINGS[".json"].includes(id)));
  const first = likely.filter((id) => all.includes(id));
  const order = [...first, ...all.filter((id) => !first.includes(id))];
  const name = nameFromFile(fileName);
  let best: { id: string; result: ForeignImport } | null = null;
  for (const id of order) {
    const read = await reader(id);
    if (!read) continue;
    let result: ForeignImport;
    try {
      result = read(source, { fileName: fileName ?? undefined, ...(name ? { name } : {}) });
    } catch {
      continue;
    }
    if (result.preset) {
      best = { id, result };
      break;
    }
    // The reader the file's ending names says best why it can't be read.
    if (!best && ENDINGS[ending]?.includes(id)) best = { id, result };
  }
  // JSON that doesn't even parse: that's what to say, whatever a reader of JSON files would.
  if (damaged && !best?.result.preset) return { error: "This file looks cut off or damaged: it isn’t complete JSON." };
  if (!best) {
    return { error: all.length ? "Sonara can’t read this. It isn’t a Sonara preset or collection, and none of the formats it knows fits." : "Sonara can’t read this. It isn’t a Sonara preset or collection." };
  }
  const { id, result } = best;
  if (!result.preset) return { error: result.problems[0]?.message ?? `This ${formatLabel(id)} can’t be read.` };
  const keep = bytes(source) <= MAX_SOURCE_BYTES && (SOURCE_FORMATS as readonly string[]).includes(id);
  const meta = record(result.preset.meta) ?? {};
  return {
    reading: {
      kind: "preset",
      format: id,
      document: result.preset,
      file: null,
      sourceText: keep ? source : null,
      sourceFormat: keep ? (id as SourceFormat) : null,
      problems: result.problems,
      notes: [...result.notes, ...(keep ? [] : ["The original file is too long to keep beside the preset: only what Sonara made of it is saved."])],
      missing: result.missing ?? [],
      compatibility: result.compatibility,
      name: text(meta.name, 100) || name,
      author: text(meta.author, 100),
      license: text(meta.license, 60),
    },
  };
}

/** What a file or a pasted text is. Never throws. */
export async function readImport(source: string, fileName: string | null = null): Promise<ReadResult> {
  const trimmed = source.replace(/^\ufeff/, "").trim();
  if (!trimmed) return { error: "There is nothing in it." };
  if (bytes(trimmed) > MAX_FILE_BYTES) return { error: "It’s larger than 3 MB, more than a preset file can be." };
  let json: unknown = undefined;
  let damaged = false;
  if (trimmed.startsWith("{") || trimmed.startsWith("[")) {
    try {
      json = JSON.parse(trimmed);
    } catch {
      damaged = true;
    }
  }
  const object = record(json);
  if (object) {
    if (object.format === "sonara.visualizer.preset") {
      try {
        return await sonaraPreset(object);
      } catch {
        return { error: "This preset couldn’t be read." };
      }
    }
    if (object.format === "sonara.visualizer.collection") return sonaraFile("collection", object);
    if (object.type === "template" && typeof object.kind === "string" && record(object.content)) {
      if (object.kind === "visualizer_preset" || object.kind === "visualizer_collection") return sonaraFile("package", object);
      return { error: "This is a template of something other than the Visualizer. Apply it from Templates." };
    }
  }
  return foreign(trimmed, fileName, object !== null, damaged);
}
