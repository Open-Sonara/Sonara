/**
 * Sonara Migration (Phase 38), MA: the client and the plain helpers of media adoption: the source's libraries, path
 * mapping suggestions and validation, a job's media side (libraries adopted, scans, Sonara Storage copies) and
 * approving the replication a migration held back; plus reading and writing a plan's media options
 * (`plan.categories.media.options`: `{ libraries?: { <library key>: { mode?, location_id? } }, location_id?,
 * authorize_move?, verify? }`) and what each media mode does to files, in words.
 * Query keys live under `migrationKeys` roots so the real-time handler's refreshes reach them.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { migrationKeys } from "./api";
import type { CategoryChoice, MediaMode, PathMapping, PathStyle, PlanView, UnicodeForm } from "./types";

const enc = encodeURIComponent;

/** A library the source reports (`GET /migration/sources/{id}/libraries`): a folder, a section, a bucket. */
export interface SourceLibrary {
  /** The library's key in the plan's media options. */
  source_id: string;
  name: string;
  /** `folder`, `sub_folder` (a folder inside a folder source), `bucket`, `prefix`, or the source's own kind. */
  kind: string | null;
  /** The folders as the source reports them. */
  paths: string[];
  item_count: number | null;
}

/** A suggested path mapping for a folder the source reports. */
export interface PathSuggestion {
  source_prefix: string;
  style: PathStyle;
  case_insensitive: boolean;
  unicode_form: UnicodeForm;
  /** Absent when no library folder looks like it (choose the library). */
  library_root_id?: UUID;
  library_name?: string;
  dest_prefix?: string;
  /** Why it was suggested, in words. */
  reason: string;
}

/** A folder source's counts (bounded: `complete` false when it stopped counting). */
export interface SurveyFacts {
  files: number;
  bytes: number;
  formats: Record<string, number>;
  unsupported: Record<string, number>;
  complete: boolean;
}

export interface PathSuggestions {
  items: PathSuggestion[];
  /** How many folders the source reported. */
  folders: number;
  survey: SurveyFacts | null;
}

export type PathExampleState = "mapped" | "missing" | "unmapped" | "refused" | "ambiguous";

export interface PathExample {
  /** As the source wrote it. */
  path: string;
  state: PathExampleState;
  library_root_id?: UUID;
  relative_path?: string;
  /** False: the file is on disk where the mapping points but not catalogued yet (a scan picks it up). */
  catalogued?: boolean;
}

/** `POST /migration/sources/{id}/path-mappings/validate`: a sample of the source's paths checked against the mappings. */
export interface PathValidation {
  sampled: number;
  mapped: number;
  /** No mapping covers them (refused and ambiguous ones included). */
  unmapped: number;
  /** A mapping covers them but there's no file there. */
  missing: number;
  /** They'd leave their library. */
  refused: number;
  /** Two files answer them. */
  ambiguous: number;
  catalogued: number;
  libraries: number;
  examples: PathExample[];
  note: string | null;
}

export interface MediaLibraryView {
  key: string;
  name: string;
  mode: MediaMode;
  library_root_id: UUID | null;
  library_name: string | null;
  sub_path: string | null;
  /** The job created this library (rollback removes it when nothing else uses it). */
  created: boolean;
  read_only: boolean | null;
  location_id: UUID | null;
  /** What the adoption did differently from what was asked, in words. */
  note: string | null;
}

export interface MediaScanView {
  library_root_id: UUID;
  library_name: string | null;
  sub_path: string | null;
  scan_id: UUID | null;
  state: string;
  files_added: number;
  files_updated: number;
  files_moved: number;
  files_missing: number;
}

export interface MediaTransferView {
  library: string;
  name: string;
  mode: "copy" | "move" | "cloud";
  location_id: UUID | null;
  location_name: string | null;
  /** The Sonara Storage migration job copying the files. */
  storage_job_id: UUID | null;
  state: string;
  items_total: number | null;
  items_done: number;
  items_failed: number;
  bytes_done: number;
  error: string | null;
}

export interface ReplicationRecord {
  at: string;
  by_id: UUID;
  files: number;
  replicated: number;
  variants: number;
}

/** `GET /migration/jobs/{id}/media`. */
export interface MediaSummary {
  phase: string | null;
  libraries: MediaLibraryView[];
  scans: MediaScanView[];
  transfers: MediaTransferView[];
  files_linked: number;
  reviews_added: number;
  /** Review items left out past the cap (listed as a failure instead). */
  reviews_over: number;
  replication: { available: boolean; on_import_rules: boolean; approved: ReplicationRecord | null };
}

export const adoptKeys = {
  libraries: (sourceId: UUID) => [...migrationKeys.source(sourceId), "libraries"] as const,
  suggestions: (sourceId: UUID) => [...migrationKeys.source(sourceId), "path-suggestions"] as const,
  validation: (sourceId: UUID) => [...migrationKeys.source(sourceId), "path-validation"] as const,
  pathMappings: (sourceId: UUID) => [...migrationKeys.source(sourceId), "path-mappings"] as const,
  media: (jobId: UUID) => [...migrationKeys.job(jobId), "media"] as const,
};

export const adoptApi = {
  /** The source's libraries (reads the source; imports nothing). */
  libraries: (sourceId: UUID) => api.get<{ items: SourceLibrary[] }>(`/migration/sources/${enc(sourceId)}/libraries`),
  /** Mapping suggestions for the folders the source reports (administrators; writes nothing). */
  suggestions: (sourceId: UUID) => api.get<PathSuggestions>(`/migration/sources/${enc(sourceId)}/path-mappings/suggestions`),
  /** Check a sample of the source's paths against the saved mappings (administrators; writes nothing). */
  validate: (sourceId: UUID, sample = 500) => api.post<PathValidation>(`/migration/sources/${enc(sourceId)}/path-mappings/validate`, undefined, { query: { sample } }),
  media: (jobId: UUID) => api.get<MediaSummary>(`/migration/jobs/${enc(jobId)}/media`),
  /** Approve the replication and streaming variants held back for the job's files (`storage.manage` too). */
  replicate: (jobId: UUID) => api.post<ReplicationRecord>(`/migration/jobs/${enc(jobId)}/media/replicate`),
};

/** What each media mode does to files, in words (labels and hints in the wizard). */
export const MEDIA_MODE_INFO: Record<MediaMode, { label: string; hint: string }> = {
  read_only: {
    label: "Read-only",
    hint: "Use the files where they are. Nothing is copied, and Sonara never changes, renames or deletes a file there. Best while you try Sonara or when another app still uses the folder.",
  },
  zero_copy: {
    label: "Zero-copy",
    hint: "Use the files where they are. Nothing is copied or moved, but the library is writable: Sonara can change files there as in any library (a duplicate merge or a quality upgrade can replace or remove one).",
  },
  copy: {
    label: "Copy",
    hint: "Copy the files to a storage location and play the verified copies. The originals stay where they are, untouched.",
  },
  move: {
    label: "Move",
    hint: "Copy the files to a storage location, verify each copy, then delete the original. Needs your authorization; files in read-only folders are only copied.",
  },
  cloud: {
    label: "Cloud copy",
    hint: "Copy the files to a cloud storage location through Sonara Storage. The originals stay where they are. Transfers and storage may cost money: the preview estimates it.",
  },
  metadata_only: {
    label: "Metadata only",
    hint: "Bring in what the source knows without adopting, copying or moving any file. Files already in a Sonara library are linked; nothing else is added.",
  },
  reference_only: {
    label: "Reference only",
    hint: "Keep the source's recordings as references only: never shown as owned or playable, and no file is touched.",
  },
};

/** The order modes are offered in (the safe ones first; move is never the default). */
export const MEDIA_MODE_ORDER: readonly MediaMode[] = ["read_only", "zero_copy", "copy", "cloud", "move", "metadata_only", "reference_only"];
export const TRANSFER_MODES: readonly MediaMode[] = ["copy", "move", "cloud"];
export const DEFAULT_MEDIA_MODE: MediaMode = "read_only";
export const VERIFY_OPTIONS = [
  { value: "checksum", label: "Checksum (reads every copy back)" },
  { value: "size", label: "Size only (faster, less certain)" },
] as const;
export type VerifyMode = (typeof VERIFY_OPTIONS)[number]["value"];

export interface LibraryOption {
  mode?: MediaMode;
  location_id?: UUID;
}

/** A plan's media options as the wizard edits them (unknown keys are kept as they are). */
export interface MediaOptions {
  /** Absent: every library but folders inside a folder source. */
  libraries?: Record<string, LibraryOption>;
  location_id?: UUID;
  authorize_move?: boolean;
  verify?: VerifyMode;
  [key: string]: unknown;
}

function isMode(value: unknown): value is MediaMode {
  return typeof value === "string" && (MEDIA_MODE_ORDER as readonly string[]).includes(value);
}

/** The plan's media choice (`categories.media`), or null when audio files aren't part of the plan. */
export function mediaChoice(plan: Pick<PlanView, "categories">): CategoryChoice | null {
  const choice = plan.categories.media;
  return choice && choice.enabled ? choice : null;
}

/** The media mode libraries get unless one says otherwise (the category's, the plan's, else read-only). */
export function defaultMode(plan: Pick<PlanView, "categories" | "media_mode">): MediaMode {
  const choice = plan.categories.media;
  const own = choice?.media_mode;
  if (isMode(own)) return own;
  if (isMode(plan.media_mode)) return plan.media_mode;
  const optional = choice?.options?.mode;
  return isMode(optional) ? optional : DEFAULT_MEDIA_MODE;
}

/** The plan's media options, normalized (a list of library keys becomes a map; odd entries are dropped). */
export function mediaOptions(plan: Pick<PlanView, "categories">): MediaOptions {
  const raw = { ...(plan.categories.media?.options ?? {}) } as Record<string, unknown>;
  const out: MediaOptions = { ...raw } as MediaOptions;
  const libraries = raw.libraries;
  if (Array.isArray(libraries)) {
    out.libraries = Object.fromEntries(libraries.filter((k): k is string => typeof k === "string").map((k) => [k, {}]));
  } else if (libraries && typeof libraries === "object") {
    out.libraries = Object.fromEntries(
      Object.entries(libraries as Record<string, unknown>).map(([key, item]) => {
        if (typeof item === "string") return [key, isMode(item) ? { mode: item } : {}];
        const value = (item && typeof item === "object" ? item : {}) as Record<string, unknown>;
        const option: LibraryOption = {};
        if (isMode(value.mode)) option.mode = value.mode;
        if (typeof value.location_id === "string") option.location_id = value.location_id;
        return [key, option];
      }),
    );
  } else {
    delete out.libraries;
  }
  if (typeof raw.location_id !== "string") delete out.location_id;
  out.authorize_move = raw.authorize_move === true;
  out.verify = raw.verify === "size" ? "size" : "checksum";
  return out;
}

/** Whether a library is adopted: picked, or (nothing picked) every library but folders inside a folder source. */
export function isSelected(options: MediaOptions, library: Pick<SourceLibrary, "source_id" | "kind">): boolean {
  if (!options.libraries) return library.kind !== "sub_folder";
  return library.source_id in options.libraries;
}

/** The mode a library runs in. */
export function libraryMode(options: MediaOptions, fallback: MediaMode, key: string): MediaMode {
  return options.libraries?.[key]?.mode ?? fallback;
}

/** Pick or drop a library; the first change turns "every library" into an explicit list of the ones shown. */
export function setSelected(options: MediaOptions, libraries: readonly Pick<SourceLibrary, "source_id" | "kind">[], key: string, selected: boolean): MediaOptions {
  const current = options.libraries ?? Object.fromEntries(libraries.filter((l) => l.kind !== "sub_folder").map((l) => [l.source_id, {}]));
  const next = { ...current };
  if (selected) next[key] = next[key] ?? {};
  else delete next[key];
  return { ...options, libraries: next };
}

/** A library's own mode (`null`: the plan's default). Picks the library if it wasn't. */
export function setLibraryMode(options: MediaOptions, libraries: readonly Pick<SourceLibrary, "source_id" | "kind">[], key: string, mode: MediaMode | null): MediaOptions {
  const picked = setSelected(options, libraries, key, true);
  const base = picked.libraries ?? {};
  const entry: LibraryOption = { ...(base[key] ?? {}) };
  if (mode === null) delete entry.mode;
  else entry.mode = mode;
  return { ...picked, libraries: { ...base, [key]: entry } };
}

/** The modes the selected libraries run in. */
export function modesInUse(options: MediaOptions, fallback: MediaMode, libraries: readonly Pick<SourceLibrary, "source_id" | "kind">[]): Set<MediaMode> {
  return new Set(libraries.filter((l) => isSelected(options, l)).map((l) => libraryMode(options, fallback, l.source_id)));
}

export interface DestinationFacts {
  id: UUID;
  name: string;
  enabled: boolean;
  writable: boolean;
  /** On this server (a local folder) rather than a cloud provider. */
  local: boolean;
}

/**
 * Why a mode can't run as chosen (null: it can), the way the server's preview says it: copies and moves need an
 * enabled, writable destination; a cloud copy needs a cloud one (an S3 source's files are adopted where they are);
 * a move needs the authorization.
 */
export function modeProblem(mode: MediaMode, input: { destination: DestinationFacts | null; authorizeMove: boolean; adapter: string; sourceLocationId?: UUID | null }): string | null {
  if (!TRANSFER_MODES.includes(mode)) return null;
  const { destination } = input;
  if (!destination) {
    if (mode === "cloud" && input.adapter === "s3") return null;
    return "Choose the storage location the files are copied to.";
  }
  if (!destination.enabled) return `The destination “${destination.name}” is turned off.`;
  if (!destination.writable) return `The destination “${destination.name}” is read-only, so nothing can be copied there.`;
  if (mode === "cloud" && destination.local) return `“${destination.name}” is a folder on this server: cloud mode copies to a cloud location.`;
  if (input.sourceLocationId && input.sourceLocationId === destination.id) return `The files are on “${destination.name}” already.`;
  if (mode === "move" && !input.authorizeMove) return "Moving deletes each original after its copy is verified: authorize it first, or choose copy, which keeps the originals.";
  return null;
}

/** The plan change that saves media options (categories are replaced as a whole, so the others are sent back as they are). */
export function mediaPlanChange(plan: Pick<PlanView, "categories">, mode: MediaMode, options: MediaOptions): { categories: PlanView["categories"] } {
  const current = plan.categories.media;
  const cleaned: Record<string, unknown> = { ...options };
  if (!cleaned.location_id) delete cleaned.location_id;
  if (!cleaned.authorize_move) delete cleaned.authorize_move;
  delete cleaned.mode;
  return {
    categories: {
      ...plan.categories,
      media: { ...(current ?? {}), enabled: current?.enabled ?? true, media_mode: mode, options: cleaned },
    },
  };
}

/** A suggestion as a mapping row (needs a library before it can be saved). */
export function suggestionRow(suggestion: PathSuggestion): MappingDraft {
  return {
    source_prefix: suggestion.source_prefix,
    style: suggestion.style,
    case_insensitive: suggestion.case_insensitive,
    unicode_form: suggestion.unicode_form,
    library_root_id: suggestion.library_root_id ?? "",
    dest_prefix: suggestion.dest_prefix ?? "",
  };
}

/** A mapping row while it's edited (`library_root_id` empty until a library is chosen). */
export type MappingDraft = Omit<PathMapping, "id" | "position">;

export const MAX_PATH_MAPPINGS = 50;

export const PATH_STYLE_LABELS: Record<PathStyle, string> = {
  posix: "Linux or macOS (/music/…)",
  windows: "Windows (D:\\Music\\…)",
  unc: "Windows share (\\\\nas\\music\\…)",
  s3: "S3 (s3://bucket/…)",
};

/** How accented names are compared: either normalized form matches both ways of writing them; "none" compares exactly. */
export const UNICODE_FORM_LABELS: Record<UnicodeForm, string> = {
  nfc: "Match accents either way (names written composed)",
  nfd: "Match accents either way (names written decomposed, as older macOS does)",
  none: "Compare names exactly as written",
};

/** A blank row, guessing the style from a prefix the way the server does. */
export function blankRow(prefix = ""): MappingDraft {
  const style = guessStyle(prefix);
  return { source_prefix: prefix, style, case_insensitive: style === "windows" || style === "unc", unicode_form: "nfc", library_root_id: "", dest_prefix: "" };
}

/** The path style a prefix is written in (as the server guesses it). */
export function guessStyle(prefix: string): PathStyle {
  const value = prefix.trim();
  const lower = value.slice(0, 5).toLowerCase();
  if (lower === "s3://") return "s3";
  if (lower === "file:") {
    const rest = value.slice(5).replace(/^\/\/(localhost)?/i, "");
    if (/^\/[A-Za-z]:/.test(rest)) return "windows";
    if (/^\/\/[^/]/.test(rest) || (/^[^/]/.test(rest) && rest.length > 0)) return "unc";
    return "posix";
  }
  if (value.startsWith("\\\\")) return "unc";
  if (/^[A-Za-z]:([\\/]|$)/.test(value)) return "windows";
  return "posix";
}

/** Why a row can't be saved (null: it can). The server checks again (and that the folder stays inside the library). */
export function rowProblem(row: MappingDraft): string | null {
  if (!row.source_prefix.trim()) return "Enter the folder as the source sees it.";
  if (row.source_prefix.length > 1000) return "The folder is too long (at most 1,000 characters).";
  if (!row.library_root_id) return "Choose the Sonara library this folder is in.";
  if (/(^|[\\/])\.\.([\\/]|$)/.test(row.dest_prefix)) return "The folder inside the library can't go up a level (“..”).";
  if (/^([\\/]|[A-Za-z]:)/.test(row.dest_prefix.trim())) return "The folder inside the library is relative to it: leave out the leading slash or drive.";
  return null;
}

/** One line about a validation result, in words. */
export function validationSummary(result: PathValidation): string {
  if (result.sampled === 0) return result.note ?? "The source didn't report any file paths to check.";
  const parts = [`${result.mapped.toLocaleString()} of ${result.sampled.toLocaleString()} sampled files resolve`];
  if (result.missing) parts.push(`${result.missing.toLocaleString()} point where there's no file`);
  if (result.unmapped) parts.push(`${result.unmapped.toLocaleString()} aren't covered by a mapping`);
  return `${parts.join(", ")}.`;
}

export const PATH_STATE_LABELS: Record<PathExampleState, string> = {
  mapped: "Resolves",
  missing: "No file there",
  unmapped: "Not covered",
  refused: "Leaves its library",
  ambiguous: "Two files match",
};

/** Plain words for a storage job's or scan's state. */
export function progressText(done: number, total: number | null): string {
  return total ? `${done.toLocaleString()} of ${total.toLocaleString()}` : done.toLocaleString();
}

const RUN_STATES: Record<string, { label: string; tone: "good" | "warning" | "bad" | "neutral" }> = {
  pending: { label: "Not started yet", tone: "neutral" },
  queued: { label: "Queued", tone: "neutral" },
  estimating: { label: "Estimating", tone: "neutral" },
  ready: { label: "Ready to start", tone: "neutral" },
  scheduled: { label: "Scheduled", tone: "neutral" },
  running: { label: "Running", tone: "neutral" },
  pausing: { label: "Pausing", tone: "warning" },
  paused: { label: "Paused", tone: "warning" },
  cancelling: { label: "Cancelling", tone: "warning" },
  cancelled: { label: "Cancelled", tone: "warning" },
  completed: { label: "Done", tone: "good" },
  completed_with_errors: { label: "Done with problems", tone: "warning" },
  failed: { label: "Failed", tone: "bad" },
  rolling_back: { label: "Putting back", tone: "warning" },
  rolled_back: { label: "Put back", tone: "neutral" },
  gone: { label: "No longer there", tone: "warning" },
  nothing: { label: "Nothing to copy", tone: "neutral" },
};

/** A scan's or a storage job's state in words, with its tone. */
export function runState(state: string): { label: string; tone: "good" | "warning" | "bad" | "neutral" } {
  return RUN_STATES[state] ?? { label: state.replace(/_/g, " "), tone: "neutral" };
}

const PHASES: Record<string, string> = {
  scan: "Scanning the adopted libraries",
  settle: "Reading the source's list of files",
  link: "Linking the source's files to Sonara's",
  transfer: "Copying files through Sonara Storage",
  done: "Done",
};

/** Where the media step is, in words (null before it starts). */
export function phaseText(phase: string | null): string | null {
  return phase ? (PHASES[phase] ?? phase) : null;
}
