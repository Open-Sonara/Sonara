/**
 * Sonara Blend (Phase 42): a track of a Blend exactly as the API sends it, and how the website plays, queues and labels
 * a list of them (docs/API.md, "Blends" → Tracks; `items.resolve` and `snapshots.view` on the server).
 *
 * Every list of tracks a Blend answers with holds `BlendItem`s (`lib/blend/types.ts`): the playlist (`/tracks`,
 * `/snapshots/{s}`, `/snapshots/{s}/changes`, previews) adds `substitute` and `new` (`BlendTrackItem`); discoveries,
 * curated tracks and the analysis add their own fields beside the same ones (the analysis sends `id`, `reason`,
 * `section` and `added_at` as null). Suggestions hold one in `item` (and `replaces`); `/votes` answers ballots by key,
 * without tracks. An item is a library track (`playable`) or a **reference**: shown with its reason, never played.
 *
 * Playback uses the server's context `{ type: "blend", id: <the Blend's id> }`, so plays count for the Blend.
 * Not desktop-synced; no `next/*` imports.
 */
import { toast } from "sonner";
import type { ApiTrack, ISODateTime, UUID } from "@/lib/api/types";
import { addTracksToQueue, playNextTracks, playTracks } from "@/lib/library/play";
import type { PlaybackContext } from "@/lib/player/types";
import type { BlendItem, BlendPerson, BlendTracks, BlendWarning } from "./types";

export type { BlendItem };

/** The playback context type of every Blend list (one of the server's queue contexts). */
export const BLEND_CONTEXT = "blend";

/** `availability.code`: how the person asking can hear it. */
export type BlendAvailability = BlendItem["availability"]["code"];
/** Why an item can't be played, with what is known about it. */
export type BlendItemReference = NonNullable<BlendItem["reference"]>;
/** Why an item is in a list: one sentence, and the people it names (only those shown to the person asking). */
export type BlendReason = NonNullable<BlendItem["reason"]>;

/** `track` is another recording the person can play in place of the Blend's own (`key` stays the Blend's). */
export interface BlendSubstitute {
  /** `same`: the same recording from another release; `version`: another version of the song. */
  kind: "same" | "version";
  label: string;
}

/** A track of a playlist (`/tracks`, `/snapshots/{s}`, changes, previews): every Blend track and two fields more. */
export interface BlendTrackItem extends BlendItem {
  substitute?: BlendSubstitute | null;
  /** It came with the current playlist (false everywhere else). */
  new?: boolean;
}

/** A playable item: its `track` is there. */
export type PlayableBlendItem<T extends BlendItem = BlendItem> = T & { track: ApiTrack; playable: true };

/** A playlist in a list (`GET /blends/{id}/snapshots`) and at the head of `/tracks` and `/snapshots/{s}`. */
export interface BlendPlaylistHead {
  id: UUID;
  number: number;
  kind: "generated" | "saved" | "reconstructed";
  title: string | null;
  trigger: string | null;
  trigger_label: string | null;
  mode: string | null;
  weighting: string | null;
  created_at: ISODateTime;
  current: boolean;
  current_from: ISODateTime | null;
  current_to: ISODateTime | null;
  keep: boolean;
  /** The period a reconstructed playlist stands for. */
  period: Record<string, unknown> | null;
  /** A reconstruction's coverage (null for any other playlist). */
  coverage: ReconstructionCoverage | null;
  tracks: number;
  /** How many tracks came and went with it (null: not known). */
  new: number | null;
  left: number | null;
  duration_ms: number | null;
  warnings: BlendWarning[];
}

/** How many people's listening is in a reconstruction (`participants`) of how many take part (`of`), and how much of
 * that time each one's listening history covers (counted over the people whose history was read; never who). Counted
 * again when somebody withdraws. */
export interface ReconstructionCoverage {
  participants: number;
  of: number;
  sufficient: number;
  partial: number;
  none: number;
}

/** Someone's part of the generated tracks (`share`) and what the weighting gives them (`weight`), in whole percent. */
export interface BlendShare extends BlendPerson {
  member_id: UUID;
  share: number;
  weight: number;
}

/** `shares`: only people who show their statistics and their name; `hidden` counts the others. */
export interface BlendShares {
  people: BlendShare[];
  hidden: number;
}

/** `GET /blends/{id}/tracks` (and `/snapshots/{s}`, which adds `rules`): the whole playlist, in order. */
export interface BlendPlaylist extends BlendTracks {
  snapshot: BlendPlaylistHead | null;
  shares: BlendShares | null;
  items: BlendTrackItem[];
}

export const NOTHING_PLAYABLE = "You can’t play any of these tracks.";

export function isPlayableItem<T extends BlendItem>(item: T): item is PlayableBlendItem<T> {
  return item.playable && item.track !== null;
}

/** The library tracks that play for `items`, in order (repeats kept); references are left out. */
export function playableTracks(items: readonly BlendItem[]): ApiTrack[] {
  return items.filter(isPlayableItem).map((item) => item.track);
}

/** How many items can't be played (references). */
export function unplayableCount(items: readonly BlendItem[]): number {
  return items.reduce((n, item) => n + (isPlayableItem(item) ? 0 : 1), 0);
}

/** The words for what plays instead, when another recording does (null otherwise). */
export function substituteNote(item: BlendItem): string | null {
  const substitute = (item as BlendTrackItem).substitute;
  return substitute && isPlayableItem(item) ? substitute.label : null;
}

/** Why an item can't be played, in the API's words; null for playable ones. */
export function unplayableReason(item: BlendItem): string | null {
  if (isPlayableItem(item)) return null;
  return item.reference?.reason_label || item.availability.label || "Can’t be played right now";
}

/** "1 track is", "3 tracks are". */
function tracksAre(n: number): string {
  return n === 1 ? "1 track is" : `${n.toLocaleString("en-US")} tracks are`;
}

/** "3 tracks are hidden by your library restrictions." (empty for none). */
export function hiddenText(hidden: number): string {
  return hidden > 0 ? `${tracksAre(hidden)} hidden by your library restrictions.` : "";
}

/** "2 tracks you can’t play are left out, as this Blend’s rules ask." (empty for none; `rules.availability` `listener`). */
export function skippedText(skipped: number): string {
  if (skipped <= 0) return "";
  return `${skipped === 1 ? "1 track you can’t play is" : `${skipped.toLocaleString("en-US")} tracks you can’t play are`} left out, as this Blend’s rules ask.`;
}

/** What a list or its actions leave out of playback: "2 tracks can’t be played by you: …" (empty for none). */
export function leftOutText(count: number, total: number): string {
  if (count <= 0) return "";
  if (count >= total) return NOTHING_PLAYABLE;
  return `${count === 1 ? "1 track can’t" : `${count.toLocaleString("en-US")} tracks can’t`} be played by you: ${count === 1 ? "it stays" : "they stay"} in the list and ${count === 1 ? "is" : "are"} left out of playback, the queue and saved playlists.`;
}

/** The playback context of a Blend: plays count for it. */
export function blendContext(blendId: string): PlaybackContext {
  return { type: BLEND_CONTEXT, id: blendId };
}

/** Where playback starts among the playable tracks: the item at `start` (an index in `items`, or the first item with
 * that key); a reference starts at the next playable item. */
function startIndex(items: readonly BlendItem[], start: string | number | undefined): number {
  if (start === undefined) return 0;
  const at = typeof start === "number" ? start : items.findIndex((item) => item.key === start);
  if (at < 0 || at >= items.length) return 0;
  let index = 0;
  for (let i = 0; i < items.length; i++) {
    if (!isPlayableItem(items[i])) continue;
    if (i >= at) return index;
    index++;
  }
  return 0;
}

/**
 * Replace the queue with the playable items (references are skipped, order and repeats kept), starting at `startKey`
 * (an item's recording key, or its index in `items`), in the Blend's context. False when nothing could play.
 */
export function playItems(items: readonly BlendItem[], startKey: string | number | undefined, options: { shuffle?: boolean; blendId: string }): boolean {
  const tracks = playableTracks(items);
  if (tracks.length === 0) {
    toast.error(NOTHING_PLAYABLE);
    return false;
  }
  return playTracks(tracks, startIndex(items, startKey), { context: blendContext(options.blendId), shuffle: options.shuffle });
}

/** Play the playable items next (after the current track). */
export function playItemsNext(items: readonly BlendItem[]): boolean {
  const tracks = playableTracks(items);
  if (tracks.length === 0) {
    toast.error(NOTHING_PLAYABLE);
    return false;
  }
  playNextTracks(tracks, { kind: "blend" });
  return true;
}

/** Add the playable items to the end of the queue. */
export function queueItems(items: readonly BlendItem[]): boolean {
  const tracks = playableTracks(items);
  if (tracks.length === 0) {
    toast.error(NOTHING_PLAYABLE);
    return false;
  }
  addTracksToQueue(tracks, { kind: "blend" });
  return true;
}
