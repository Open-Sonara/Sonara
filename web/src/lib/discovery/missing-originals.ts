/**
 * Phase 33: words and rules for missing originals (§48.12): statuses, where an original's identity comes from,
 * source availability, and which actions a person may take on a row (the server enforces the same permissions).
 */
import type { MissingOriginal, MissingOriginalAction, MissingOriginalStatus, OriginalIdentity, RecordingRef } from "@/lib/api/types";
import type { Tone } from "./external";

export const MISSING_STATUS: Record<MissingOriginalStatus, { label: string; tone: Tone; help: string }> = {
  missing: { label: "Not found yet", tone: "neutral", help: "No candidate has been found on your services." },
  candidate: { label: "Candidate found", tone: "good", help: "A recording that matches the original was found." },
  wishlisted: { label: "On a wishlist", tone: "neutral", help: "Someone added the original to their wishlist." },
  acquiring: { label: "Being acquired", tone: "warning", help: "A download of the original is on its way." },
  resolved: { label: "In the library", tone: "good", help: "The original is in the library and linked." },
  ignored: { label: "Ignored", tone: "neutral", help: "Sonara stopped looking for this original." },
  rejected: { label: "Rejected", tone: "bad", help: "Every candidate found so far was rejected." },
};

/** Filters offered on the collection, in order. `open` is everything not resolved or ignored. */
export const MISSING_FILTERS: { value: string; label: string }[] = [
  { value: "open", label: "Open" },
  { value: "candidate", label: "Candidate found" },
  { value: "missing", label: "Not found yet" },
  { value: "wishlisted", label: "On a wishlist" },
  { value: "acquiring", label: "Being acquired" },
  { value: "rejected", label: "Rejected" },
  { value: "ignored", label: "Ignored" },
  { value: "resolved", label: "In the library" },
  { value: "all", label: "All" },
];

export const IDENTITY_TEXT: Record<OriginalIdentity, string> = {
  musicbrainz: "MusicBrainz names the recording it was made from",
  cover_artist: "Made from a cover named in its credits",
  credit: "The original artist is credited",
  performer: "Assumed to be by the same artist",
  person: "Chosen by a person",
  none: "Only the title is known, so the original isn’t established",
};

export function identityText(identity: OriginalIdentity | null | undefined): string {
  return identity ? IDENTITY_TEXT[identity] : "";
}

export const AVAILABILITY_TEXT: Record<"available" | "unavailable" | "unknown", { label: string; tone: Tone }> = {
  available: { label: "Authorized source found", tone: "good" },
  unavailable: { label: "No authorized source", tone: "bad" },
  unknown: { label: "Sources not checked", tone: "neutral" },
};

/** "Made from" for edits and remixes, "Performs the same song" for covers and other performances. */
export function relationshipText(row: Pick<MissingOriginal, "relationship">): string {
  return row.relationship === "derived_from" ? "Made from the original" : "Another performance of the song";
}

/** "Earliest known: Song by Artist (1984)". */
export function recordingRefText(label: string, ref: RecordingRef | null | undefined): string | null {
  if (!ref) return null;
  const by = ref.artists.length ? ` by ${ref.artists.join(", ")}` : "";
  return `${label}: ${ref.title}${by}${ref.release_year ? ` (${ref.release_year})` : ""}`;
}

export interface MissingPermissions {
  canStream: boolean;
  canAcquire: boolean;
  canReview: boolean;
}

/** The bulk actions a person may take, in the order the toolbar shows them. */
export function bulkActions(perms: MissingPermissions): MissingOriginalAction[] {
  const out: MissingOriginalAction[] = [];
  if (perms.canStream) out.push("wishlist", "find_source");
  if (perms.canAcquire) out.push("acquire");
  if (perms.canReview) out.push("confirm", "reject", "ignore");
  if (perms.canStream) out.push("search", "dismiss");
  return out;
}

/** The actions one row offers (a candidate is needed for most of them). */
export function rowActions(row: Pick<MissingOriginal, "status" | "candidate" | "wishlist" | "confirmed" | "version_types">, perms: MissingPermissions): MissingOriginalAction[] {
  const out: MissingOriginalAction[] = [];
  const has = row.candidate !== null;
  const open = row.status !== "resolved" && row.status !== "ignored";
  const busy = row.wishlist !== null && ["awaiting_approval", "queued", "processing", "added"].includes(row.wishlist.status);
  if (open && has && perms.canStream && !row.wishlist) out.push("wishlist");
  if (open && has && perms.canAcquire && !busy) out.push("acquire");
  if (open && has && perms.canStream && !busy) out.push("find_source");
  if (open && perms.canStream) out.push("search");
  if (open && has && perms.canReview && !row.confirmed) out.push("confirm");
  if (open && has && perms.canReview) out.push("reject");
  if (open && has && perms.canStream) out.push("dismiss");
  if (perms.canReview) out.push(row.status === "ignored" ? "unignore" : "ignore");
  if (open && perms.canAcquire && row.version_types.length > 0) out.push("always");
  return out;
}

export const ACTION_LABELS: Record<MissingOriginalAction, string> = {
  wishlist: "Add to wishlist",
  acquire: "Request",
  find_source: "Find an authorized source",
  search: "Search services again",
  dismiss: "Not this one (for me)",
  confirm: "Confirm original",
  reject: "Reject candidate",
  ignore: "Ignore",
  unignore: "Look for it again",
  always: "Always acquire originals of this type",
};

/** The toast after a bulk action: "2 added to your wishlist; 1 couldn’t be (No candidate…)". */
export function bulkResultText(action: MissingOriginalAction, results: { ok: boolean; message: string | null }[]): string {
  const done = results.filter((r) => r.ok).length;
  const failed = results.filter((r) => !r.ok);
  const verb: Record<MissingOriginalAction, string> = {
    wishlist: "added to your wishlist",
    acquire: "requested",
    find_source: "being searched for a source",
    search: "searched again",
    dismiss: "dismissed for you",
    confirm: "confirmed",
    reject: "rejected",
    ignore: "ignored",
    unignore: "looked for again",
    always: "set to acquire automatically",
  };
  const head = `${done} ${verb[action]}`;
  if (failed.length === 0) return `${head}.`;
  const why = failed[0]?.message ? ` (${failed[0].message})` : "";
  return `${head}; ${failed.length} couldn’t be${why}.`;
}
