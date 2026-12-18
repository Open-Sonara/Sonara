/**
 * Sonara Time Machine (Phase 41): the resolved items every Time Machine list holds (`items.resolve` on the server;
 * docs/API.md "Time Machine → Recordings") and how the web plays, queues and labels them. An item is a library track
 * (`playable`) or a **reference**: shown with its reason, never played. Playback uses the client-only context
 * `{ type: "timemachine", id }`: it isn't one of the server's queue contexts, so `lib/player` keeps it in the browser
 * (nothing changes there). Labels prefer the API's own words (`reason_label`, `substitution.reason`) and fall back to
 * the same words here.
 * Not desktop-synced; no `next/*` imports.
 */
import { toast } from "sonner";
import type { ApiTrack } from "@/lib/api/types";
import { addTracksToQueue, playNextTracks, playTracks } from "@/lib/library/play";
import type { PlaybackContext } from "@/lib/player/types";
import { formatDay } from "./format";
import type { TimeMachineItem } from "./types";

export type { TimeMachineItem };
export type ItemReference = NonNullable<TimeMachineItem["reference"]>;
export type ItemSubstitution = NonNullable<TimeMachineItem["substitution"]>;
/** Entry kinds (decisions §3); the server may add others, so `TimeMachineItem.kind` stays a string. */
export type ItemKind = "memory" | "owned_then" | "recommendation" | "reference";
/** A playable item: its `track` is there. */
export type PlayableItem = TimeMachineItem & { track: ApiTrack; playable: true };

/** The playback context type of every Time Machine list (client-only: not in `SERVER_CONTEXT_TYPES`). */
export const TIME_MACHINE_CONTEXT = "timemachine";

/** Evidence kinds (`registry.EVIDENCE_KINDS`): what an item rests on. */
export const EVIDENCE_KIND_LABELS: Record<string, string> = {
  played: "Played",
  aggregate: "Imported totals",
  playlist: "In a playlist",
  owned: "In your library",
  favorite: "Favorite",
  rating: "Your rating today",
  recommended: "Suggestion",
};

export const ENTRY_KIND_LABELS: Record<ItemKind, string> = {
  memory: "Played then",
  owned_then: "In your library then",
  recommendation: "Suggestion",
  reference: "Can’t be played now",
};

/** Why an item is a reference (`registry.REFERENCE_REASONS`), when the API sends no `reason_label`. */
export const REFERENCE_REASON_LABELS: Record<string, string> = {
  deleted: "Deleted from your library",
  file_missing: "The file is missing",
  storage_unavailable: "Stored where Sonara can’t read it right now",
  not_imported: "Not in your library",
  unmatched_reference: "Known from a reference, not matched to a library recording",
  version_missing: "Another version is in your library, not this one",
};

/** What plays for a recording (`identity.REASONS`), when the API sends no `substitution.reason`. */
export const SUBSTITUTION_LABELS: Record<string, string> = {
  exact: "Same recording, current file",
  equivalent: "Same recording, any available file",
  related_approved: "A version you approved to play instead",
};

export const NOTHING_PLAYABLE = "None of these recordings can be played now.";

export function isPlayableItem(item: TimeMachineItem): item is PlayableItem {
  return item.playable && item.track !== null;
}

/** The library tracks that play for `items`, in order (repeats kept); references are left out. */
export function playableTracks(items: readonly TimeMachineItem[]): ApiTrack[] {
  return items.filter(isPlayableItem).map((item) => item.track);
}

/** How many items can't be played (references). */
export function referenceCount(items: readonly TimeMachineItem[]): number {
  return items.reduce((n, item) => n + (isPlayableItem(item) ? 0 : 1), 0);
}

/** "2 recordings that can’t be played now were left out." (empty for none). */
export function leftOutText(count: number): string {
  if (count <= 0) return "";
  return count === 1 ? "1 recording that can’t be played now was left out." : `${count.toLocaleString("en-US")} recordings that can’t be played now were left out.`;
}

/** The track id a `t:<id>` recording key names (null for `x:` and `s:` keys). */
export function keyTrackId(key: string): string | null {
  return key.startsWith("t:") ? key.slice(2) : null;
}

/** The evidence kinds an item carries (`evidence.kinds`). */
export function evidenceKinds(item: TimeMachineItem): string[] {
  const kinds = item.evidence?.kinds;
  return Array.isArray(kinds) ? kinds.filter((k): k is string => typeof k === "string") : [];
}

/** Badge labels for an item's evidence kinds, in the order the API gave them. */
export function evidenceKindLabels(item: TimeMachineItem): string[] {
  return evidenceKinds(item).map((k) => EVIDENCE_KIND_LABELS[k] ?? k);
}

/** A suggestion (inferred, never a memory): always labelled so wherever it's shown. */
export function isSuggestion(item: TimeMachineItem): boolean {
  return item.kind === "recommendation" || evidenceKinds(item).includes("recommended");
}

/** Why a reference can't be played, in the API's words; null for playable items. */
export function referenceReason(item: TimeMachineItem): string | null {
  if (isPlayableItem(item)) return null;
  const reference = item.reference;
  if (reference?.reason_label) return reference.reason_label;
  if (reference?.reason) return REFERENCE_REASON_LABELS[reference.reason] ?? "Can’t be played now";
  return "Can’t be played now";
}

/**
 * What plays instead, in the API's words. `"changed"` (default): only when another recording than the key names plays
 * (an approved version); `"all"`: also "Same recording, current file" and the like; `"none"`: never.
 */
export function substitutionNote(item: TimeMachineItem, show: "changed" | "all" | "none" = "changed"): string | null {
  const sub = item.substitution;
  if (!sub || show === "none" || !isPlayableItem(item)) return null;
  if (show === "changed" && keyTrackId(item.key) === sub.track_id) return null;
  return sub.reason || SUBSTITUTION_LABELS[sub.mode] || null;
}

function text(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function count(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function times(n: number): string {
  return n === 1 ? "once" : `${n.toLocaleString("en-US")} times`;
}

/** `first_known` (first known listens put it on the item; some areas in its evidence). */
function firstKnownDay(item: TimeMachineItem): string | null {
  const own = (item as unknown as { first_known?: unknown }).first_known ?? item.evidence?.first_known;
  if (own && typeof own === "object") return text((own as { day?: unknown }).day);
  return null;
}

/**
 * A plain line saying what an item rests on, from the evidence fields the areas share: the API's `reason_label` (or a
 * suggestion's `reason` sentence), "Played 42 times in 2019" (`plays` of `played` evidence; `period` names the period),
 * imported totals, "First known listen: 3 May 2019", "Last played Mar 1, 2019". Null when there's nothing to say;
 * areas with other evidence pass their own line to the list.
 */
export function evidenceSummary(item: TimeMachineItem, options: { period?: string } = {}): string | null {
  const evidence = item.evidence ?? {};
  const kinds = evidenceKinds(item);
  const parts: string[] = [];
  const reason = text(evidence.reason_label) ?? (typeof evidence.reason === "string" && /\s/.test(evidence.reason.trim()) ? evidence.reason.trim() : null);
  if (reason) parts.push(reason);
  const plays = count(evidence.plays);
  if (plays !== null && plays > 0) {
    if (kinds.includes("played")) parts.push(`Played ${times(plays)}${options.period ? ` in ${options.period}` : ""}`);
    else if (kinds.includes("aggregate")) parts.push(`${plays.toLocaleString("en-US")} ${plays === 1 ? "play" : "plays"} in imported totals (no dates)`);
  }
  const first = firstKnownDay(item);
  if (first) parts.push(`First known listen: ${formatDay(first, "long")}`);
  const last = text(evidence.last_played_on);
  if (last) parts.push(`Last played ${formatDay(last)}`);
  return parts.length ? parts.join(" · ") : null;
}

/** The playback context of a Time Machine list (`id`: the list's own id, e.g. `mix:<id>` or `on-this-day:2019`). */
export function timeMachineContext(id: string | null): PlaybackContext {
  return { type: TIME_MACHINE_CONTEXT, id };
}

/** Where playback starts: the item at `startAt` (a position, or the first item with that key), or the next playable one. */
function startIndex(items: readonly TimeMachineItem[], startAt: string | number | undefined): number {
  if (startAt === undefined) return 0;
  const at = items.findIndex((item) => (typeof startAt === "number" ? item.position === startAt : item.key === startAt));
  if (at < 0) return 0;
  let index = 0;
  for (let i = 0; i < items.length; i++) {
    if (!isPlayableItem(items[i])) continue;
    if (i >= at) return index;
    index++;
  }
  return 0;
}

/**
 * Replace the queue with the playable items (references are skipped, order and repeats kept), starting at `startAt`
 * (an item's position or key; a reference starts at the next playable item). False when nothing could play.
 */
export function playItems(
  items: readonly TimeMachineItem[],
  startAt?: string | number,
  options: { shuffle?: boolean; contextId?: string | null } = {},
): boolean {
  const tracks = playableTracks(items);
  if (tracks.length === 0) {
    toast.error(NOTHING_PLAYABLE);
    return false;
  }
  return playTracks(tracks, startIndex(items, startAt), { context: timeMachineContext(options.contextId ?? null), shuffle: options.shuffle });
}

/** Play the playable items next (after the current track). */
export function playItemsNext(items: readonly TimeMachineItem[]): boolean {
  const tracks = playableTracks(items);
  if (tracks.length === 0) {
    toast.error(NOTHING_PLAYABLE);
    return false;
  }
  playNextTracks(tracks, { kind: "time_machine" });
  return true;
}

/** Add the playable items to the end of the queue. */
export function queueItems(items: readonly TimeMachineItem[]): boolean {
  const tracks = playableTracks(items);
  if (tracks.length === 0) {
    toast.error(NOTHING_PLAYABLE);
    return false;
  }
  addTracksToQueue(tracks, { kind: "time_machine" });
  return true;
}
