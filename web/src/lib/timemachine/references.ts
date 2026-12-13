/**
 * Sonara Time Machine (Phase 41), W3: what memories and life chapters refer to (docs/API.md "References"): a track,
 * album, artist, playlist, reconstructed listening session, listening era, life chapter, date range or recording
 * (by recording key). The server saves a name with each reference, so one whose target was deleted still reads
 * (`status: "gone"`), and one the person's library restrictions hide now reads without its name (`hidden`).
 * Not desktop-synced; no `next/*` imports.
 */
import type { UUID } from "@/lib/api/types";
import type { TimeMachineItem } from "./types";

export type ReferenceKind = "track" | "album" | "artist" | "playlist" | "session" | "era" | "chapter" | "range" | "recording";
export type ReferenceStatus = "available" | "unavailable" | "gone" | "hidden";

export const MAX_REFERENCES = 50;

/** A reference as the API sends it. */
export interface Reference {
  id: UUID;
  position: number;
  kind: ReferenceKind;
  target_id: UUID | null;
  key: string | null;
  status: ReferenceStatus;
  status_label: string | null;
  label: string | null;
  subtitle: string | null;
  from_snapshot: boolean;
  /** Tracks and recordings: the Time Machine item (playable, or a reference with its reason). */
  item: TimeMachineItem | null;
  /** A session's `{ day, start, end, approximate, plays, … }`, an era's or chapter's `{ start_day, end_day, period }`, a range's `{ start, end }`. */
  data: Record<string, unknown>;
}

/** A reference as the API takes it. */
export interface ReferenceInput {
  kind: ReferenceKind;
  id?: UUID;
  key?: string;
  start?: string;
  end?: string;
  gap_min?: number;
  title?: string;
  artist?: string;
  album?: string;
}

/** A reference in a form: what is sent, and how it reads until the server answers. */
export interface DraftReference {
  input: ReferenceInput;
  label: string;
  subtitle: string | null;
  /** A note the form shows (e.g. "No longer in your library"). */
  status: string | null;
  /** False for references that can't be sent again as they are (gone or hidden targets). */
  keepable: boolean;
}

export const REFERENCE_KIND_LABELS: Record<ReferenceKind, string> = {
  track: "Recording",
  recording: "Recording",
  album: "Album",
  artist: "Artist",
  playlist: "Playlist",
  session: "Listening session",
  era: "Listening era",
  chapter: "Life chapter",
  range: "Dates",
};

/** A stable identity for a draft reference (the server keeps the same target once). */
export function referenceIdentity(input: ReferenceInput): string {
  if (input.kind === "range") return `range:${input.start}..${input.end}`;
  if (input.kind === "recording") return `recording:${input.key}`;
  return `${input.kind}:${input.id ?? input.key ?? ""}`;
}

/** The input that makes the same reference again, or null when it can't be sent again (hidden, or a gone target). */
export function referenceInput(ref: Reference): ReferenceInput | null {
  if (ref.status === "hidden") return null;
  const data = ref.data ?? {};
  switch (ref.kind) {
    case "range":
      return typeof data.start === "string" && typeof data.end === "string" ? { kind: "range", start: data.start, end: data.end } : null;
    case "recording":
      if (!ref.key) return null;
      return { kind: "recording", key: ref.key, ...(ref.label ? { title: ref.label } : {}), ...(ref.subtitle ? { artist: ref.subtitle } : {}) };
    case "session":
      if (ref.status === "gone" || !ref.target_id) return null;
      return { kind: "session", id: ref.target_id, ...(typeof data.gap_min === "number" ? { gap_min: data.gap_min } : {}) };
    default:
      if (ref.status === "gone" || !ref.target_id) return null;
      return { kind: ref.kind, id: ref.target_id };
  }
}

/** How a stored reference reads in a form. */
export function draftFromReference(ref: Reference): DraftReference {
  const input = referenceInput(ref);
  return {
    input: input ?? { kind: ref.kind },
    label: ref.label ?? ref.status_label ?? REFERENCE_KIND_LABELS[ref.kind],
    subtitle: ref.subtitle,
    status: ref.status === "available" ? null : ref.status_label,
    keepable: input !== null,
  };
}

/** The references a form sends: keepable ones, each target once, at most 50. */
export function referencesToSend(drafts: readonly DraftReference[]): ReferenceInput[] {
  const seen = new Set<string>();
  const out: ReferenceInput[] = [];
  for (const draft of drafts) {
    if (!draft.keepable) continue;
    const id = referenceIdentity(draft.input);
    if (seen.has(id)) continue;
    seen.add(id);
    out.push(draft.input);
  }
  return out.slice(0, MAX_REFERENCES);
}

/** Where a reference leads in the app, or null (deleted, hidden, a range, a session or recording, or a page that isn't built). */
export function referenceHref(ref: Pick<Reference, "kind" | "target_id" | "status">, built: { eras: boolean; chapters: boolean }): string | null {
  if (ref.status === "hidden" || ref.status === "gone") return null;
  const id = ref.target_id;
  switch (ref.kind) {
    case "album":
      return id ? `/albums/${id}` : null;
    case "artist":
      return id ? `/artists/${id}` : null;
    case "playlist":
      return id ? `/playlists/${id}` : null;
    case "era":
      return id && built.eras ? `/time-machine/eras/${id}` : null;
    case "chapter":
      return id && built.chapters ? `/time-machine/chapters/${id}` : null;
    default:
      return null;
  }
}

/** The text under a reference's name: a session's day and plays, a range's days, an era's or chapter's span. */
export function referenceDetail(ref: Pick<Reference, "kind" | "data" | "subtitle">): string | null {
  const data = ref.data ?? {};
  if (ref.kind === "session") {
    const plays = typeof data.plays === "number" ? `${data.plays.toLocaleString("en-US")} ${data.plays === 1 ? "play" : "plays"}` : null;
    // the sources by the names they had then ("Played in Sonara", an imported source's name)
    const sources = Array.isArray(data.sources) ? data.sources.filter((s): s is string => typeof s === "string" && s.length > 0) : [];
    return [plays, data.approximate ? "approximate times" : null, sources.length ? `from ${sources.join(", ")}` : null, "reconstructed from your plays"].filter(Boolean).join(" · ");
  }
  return ref.subtitle ?? null;
}
